"""Pool water chemistry: a Python port of the PoolPro app's dosing engine (pool-chem-app, lib/feature/chem/*.dart and
poolLitres in lib/feature/pool_edit_screen.dart, Dart → Python).

- Doses: ppm × litres ÷ 1000 = grams of the pure chemical, divided by the label strength. Liquid chlorine by trade
  percent (g Cl2 per 100 mL), bleach by weight percent with its density, muriatic acid by molarity.
- pH and TA: a carbonate model of the water (carbonate, cyanurate, borate and water alkalinity), so acid, soda ash,
  borax and baking soda doses follow the pool's own TA, CYA and borates, and each dose is worked out on the water the
  one before it leaves.
- Chlorine targets: TFP's FC/CYA chart. Ranges: TFP Recommended Levels, or pool-store numbers (Maryland Department of
  Health "Water Balance Parameters", ANSI/APSP/ICC-11, Hayward AquaRite).
- CSI: Chem Geek's approximation as TFP Pool Math computes it (TFP thread 19688). LSI: Carrier's formula.

Pure functions, no I/O.
"""
import math
from dataclasses import dataclass, field

LITRES_PER_GALLON = 3.785411784
ML_PER_FL_OZ = 29.5735295625
G_PER_OZ = 28.349523125
M_PER_FT = 0.3048
DEFAULT_TEMP_C = 26.7  # 80 °F, when no water temperature was measured


# --- water_model.dart ---------------------------------------------------------------------------------------------
class Mw:
    """Molar masses (g/mol). TA and CH are reported as CaCO3, CYA as cyanuric acid, borates as boron, salt as NaCl."""
    caco3_eq = 50.04
    caco3 = 100.09
    cya = 129.07
    boron = 10.81
    cl2 = 70.906
    naocl = 74.44
    nahco3 = 84.007
    na2co3 = 105.99
    borax = 381.37
    hcl = 36.46
    nahso4 = 120.06
    cacl2 = 110.98


PK_CARBONIC1, PK_CARBONIC2, PK_CYANURIC, PK_BORIC, PK_WATER = 6.3, 10.2, 6.83, 9.11, 14.0


def _fraction(pk: float, ph: float) -> float:
    return 1 / (1 + 10 ** (pk - ph))


def _carbonate_factor(ph: float) -> float:
    h = 10 ** -ph
    k1 = 10 ** -PK_CARBONIC1
    k2 = 10 ** -PK_CARBONIC2
    d = h * h + k1 * h + k1 * k2
    return (k1 * h + 2 * k1 * k2) / d


def _water(ph: float) -> float:
    return (10 ** (ph - PK_WATER) - 10 ** -ph) * 1000


@dataclass(frozen=True)
class Water:
    """Pool water as an acid/base system, mmol/L: total carbonate, cyanuric acid, boron; alkalinity in meq/L."""
    ct: float
    cya: float
    boron: float
    alk: float

    @staticmethod
    def from_test(ph: float, ta: float, cya_ppm: float = 0, borates_ppm: float = 0) -> "Water":
        cya = cya_ppm / Mw.cya
        boron = borates_ppm / Mw.boron
        alk = ta / Mw.caco3_eq
        carb_alk = alk - cya * _fraction(PK_CYANURIC, ph) - boron * _fraction(PK_BORIC, ph) - _water(ph)
        ct = max(0.0, carb_alk) / _carbonate_factor(ph)
        return Water(ct, cya, boron, alk)

    @property
    def ta_ppm(self) -> float:
        return self.alk * Mw.caco3_eq

    def alk_at(self, ph: float) -> float:
        return (self.ct * _carbonate_factor(ph) + self.cya * _fraction(PK_CYANURIC, ph)
                + self.boron * _fraction(PK_BORIC, ph) + _water(ph))

    @property
    def ph(self) -> float:
        lo, hi = 3.0, 12.0
        for _ in range(60):  # fixed bisection: alkalinity rises with pH
            mid = (lo + hi) / 2
            if self.alk_at(mid) < self.alk:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2

    def add_acid(self, mmol: float) -> "Water":
        return Water(self.ct, self.cya, self.boron, self.alk - mmol)

    def add_bicarbonate(self, mmol: float) -> "Water":
        return Water(self.ct + mmol, self.cya, self.boron, self.alk + mmol)

    def add_carbonate(self, mmol: float) -> "Water":
        return Water(self.ct + mmol, self.cya, self.boron, self.alk + 2 * mmol)

    def add_borax(self, mmol: float) -> "Water":
        return Water(self.ct, self.cya, self.boron + 4 * mmol, self.alk + 2 * mmol)

    def acid_to(self, target: float) -> float:
        return max(0.0, self.alk - self.alk_at(target))

    def carbonate_to(self, target: float) -> float:
        return max(0.0, (self.alk_at(target) - self.alk) / (2 - _carbonate_factor(target)))

    def borax_to(self, target: float) -> float:
        return max(0.0, (self.alk_at(target) - self.alk) / (2 - 4 * _fraction(PK_BORIC, target)))


# --- balance.dart -------------------------------------------------------------------------------------------------
def carbonate_alkalinity(ph: float, ta: float, cya: float = 0, borates: float = 0) -> float:
    return ta - 0.38772 * cya / (1 + 10 ** (6.83 - ph)) - 4.63 * borates / (1 + 10 ** (9.11 - ph))


def csi(ph: float, ta: float, ch: float, cya: float = 0, salt: float = 0, borates: float = 0,
        temp_c: float = DEFAULT_TEMP_C) -> float | None:
    carb = carbonate_alkalinity(ph, ta, cya, borates)
    if ch <= 0 or carb <= 0:
        return None
    extra_nacl = max(0.0, salt - 1.168 * ch)
    ionic = (1.5 * ch + ta) / 50045 + extra_nacl / 58440
    s = math.sqrt(ionic)
    return ph - 6.9395 + math.log10(ch) + math.log10(carb) - 2.56 * s / (1 + 1.65 * s) - 1412.5 / (temp_c + 273.15)


def lsi(ph: float, ta: float, ch: float, cya: float = 0, salt: float = 0, borates: float = 0,
        temp_c: float = DEFAULT_TEMP_C) -> float | None:
    carb = carbonate_alkalinity(ph, ta, cya, borates)
    if ch <= 0 or carb <= 0:
        return None
    tds = max(1000.0, salt)
    a = (math.log10(tds) - 1) / 10
    b = -13.12 * math.log10(temp_c + 273) + 34.55
    c = math.log10(ch) - 0.4
    d = math.log10(carb)
    return ph - ((9.3 + a + b) - (c + d))


def balance_state(index: float) -> str:
    return "corrosive" if index < -0.3 else "scaling" if index > 0.3 else "balanced"


# --- targets.dart -------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FcLevels:
    min: float
    target_low: float
    target_high: float
    slam: float
    off_chart: bool = False
    usual: float = 0


# TFP "The Free Chlorine and Cyanuric Acid Relationship" (troublefreepool.com, retrieved 2026-10-25).
LIQUID_CHART = {20: (2, 3, 5), 30: (2, 4, 6), 40: (3, 5, 7), 50: (4, 6, 8), 60: (5, 7, 9), 70: (5, 8, 10),
                80: (6, 9, 11), 90: (7, 10, 12), 100: (8, 11, 13)}
SWG_CHART = {20: (2, 3, 5), 30: (2, 3, 6), 40: (2, 3, 7), 50: (2, 3, 8), 60: (3, 4, 9), 70: (3, 5, 10),
             80: (4, 6, 11), 90: (4, 6, 12), 100: (5, 7, 13)}
SLAM_CHART = {20: 10, 30: 12, 40: 16, 50: 20, 60: 24, 70: 28, 80: 31, 90: 35, 100: 39}


def _round_half_up(v: float) -> float:
    """Dart's round(): halves away from zero (Python's round() rounds them to even)."""
    return float(math.floor(v + 0.5)) if v >= 0 else -float(math.floor(-v + 0.5))


def _ri(v: float) -> int:
    return int(_round_half_up(v))


def fc_levels(cya: float, sanitizer: str) -> FcLevels:
    """TFP rounds a CYA reading up to the next 10 before reading the chart; above 100 the 100 row is scaled."""
    row = math.ceil(cya / 10) * 10
    key = min(max(row, 20), 100)
    lo_, low, high = (SWG_CHART if sanitizer == "swg" else LIQUID_CHART)[key]
    slam = SLAM_CHART[key]
    swg = sanitizer == "swg"
    if row <= 100:
        return FcLevels(lo_, low, high, slam, usual=low if swg else high)
    f = row / 100
    r = lambda v: _round_half_up(v * f)  # noqa: E731
    return FcLevels(r(lo_), r(low), r(high), r(slam), off_chart=True, usual=r(low) if swg else r(high))


@dataclass(frozen=True)
class Range:
    min: float
    ideal_low: float
    ideal_high: float
    max: float


class TfpLevels:
    """TFP "What Are My Ideal Pool Levels?" (retrieved 2026-10-25)."""
    ph = Range(7.2, 7.6, 7.8, 8.0)
    ta = Range(50, 60, 80, 90)
    cc = 0.5

    @staticmethod
    def ch(surface: str) -> Range:
        return Range(0, 50, 550, 650) if surface == "vinyl" else Range(250, 350, 550, 650)

    @staticmethod
    def cya(sanitizer: str) -> Range:
        return Range(60, 70, 80, 90) if sanitizer == "swg" else Range(30, 40, 50, 60)


class StoreLevels:
    """Maryland Department of Health "Water Balance Parameters" (read 2026-11-19), CH maximum from
    ANSI/APSP/ICC-11, salt-pool CYA from Hayward AquaRite."""
    fc_min, fc_low, fc_high = 1.5, 2.0, 3.0
    ph = Range(7.2, 7.4, 7.6, 7.8)
    ta = Range(60, 80, 120, 180)

    @staticmethod
    def ch(surface: str) -> Range:
        return Range(0, 200, 400, 1000) if surface == "vinyl" else Range(150, 200, 400, 1000)

    @staticmethod
    def cya(sanitizer: str) -> Range:
        return Range(30, 60, 80, 100) if sanitizer == "swg" else Range(30, 40, 50, 100)


@dataclass(frozen=True)
class Standard:
    approach: str  # "tfp" or "store"

    @property
    def levels(self):
        return StoreLevels if self.approach == "store" else TfpLevels

    @property
    def ph(self) -> Range:
        return self.levels.ph

    @property
    def ta(self) -> Range:
        return self.levels.ta

    def ch(self, surface: str) -> Range:
        return self.levels.ch(surface)

    def cya(self, sanitizer: str) -> Range:
        return self.levels.cya(sanitizer)

    def fc(self, cya: float, sanitizer: str) -> FcLevels:
        t = fc_levels(cya, sanitizer)
        if self.approach == "tfp":
            return t
        return FcLevels(StoreLevels.fc_min, StoreLevels.fc_low, StoreLevels.fc_high, t.slam, off_chart=t.off_chart,
                        usual=StoreLevels.fc_high)

    def defaults(self, surface: str, sanitizer: str) -> "Targets":
        if self.approach == "tfp":
            return Targets(ph=7.5, ta=70, ch=0 if surface == "vinyl" else 350, cya=70 if sanitizer == "swg" else 40,
                           salt=3200)
        return Targets(fc=StoreLevels.fc_high, ph=7.5, ta=100, ch=0 if surface == "vinyl" else 300,
                       cya=70 if sanitizer == "swg" else 40, salt=3200)


@dataclass(frozen=True)
class Targets:
    ph: float
    ta: float
    ch: float
    cya: float
    salt: float
    fc: float | None = None  # None: from the FC/CYA chart


def replace_share(current: float, target: float, fill: float = 0) -> float | None:
    """Share of the water to drain and refill to bring current down to target; None when replacing can't."""
    if current <= target:
        return 0
    if target <= fill:
        return None
    return min(1.0, (current - target) / (current - fill))


# --- products.dart ------------------------------------------------------------------------------------------------
KIND_ROLE = {
    "liquid_chlorine": "chlorine", "bleach": "chlorine", "cal_hypo": "chlorine", "dichlor": "chlorine",
    "trichlor": "chlorine", "muriatic_acid": "acid", "dry_acid": "acid", "soda_ash": "ph_up", "borax": "ph_up",
    "baking_soda": "alkalinity", "calcium_chloride": "calcium", "stabilizer": "stabilizer", "salt": "salt",
}
LIQUID_KINDS = {"liquid_chlorine", "bleach", "muriatic_acid"}

# Label strengths sold for each kind, with room around them (products.dart strengthRange).
STRENGTH_RANGE = {
    "liquid_chlorine": (3.0, 20.0), "bleach": (3.0, 15.0), "cal_hypo": (40.0, 80.0), "dichlor": (50.0, 65.0),
    "trichlor": (85.0, 95.0), "muriatic_acid": (5.0, 40.0), "dry_acid": (80.0, 100.0), "soda_ash": (90.0, 100.0),
    "borax": (90.0, 100.0), "baking_soda": (90.0, 100.0), "salt": (90.0, 100.0), "calcium_chloride": (70.0, 100.0),
    "stabilizer": (30.0, 100.0),
}

HALF_LIFE_DAYS, HOT_HALF_LIFE_DAYS = 180.0, 48.0  # PHTA liquid chlorine fact sheet (March 2020)


@dataclass(frozen=True)
class Product:
    id: str
    name: str
    kind: str
    strength: float  # label %

    @property
    def role(self) -> str:
        return KIND_ROLE[self.kind]

    @property
    def liquid(self) -> bool:
        return self.kind in LIQUID_KINDS

    @property
    def chlorine_grams_per_litre(self) -> float:
        if self.kind == "liquid_chlorine":
            return self.strength * 10
        if self.kind == "bleach":
            return self.strength * 10 * (1.0174 + 0.01003 * self.strength) * Mw.cl2 / Mw.naocl
        return 0

    @property
    def acid_molar(self) -> float:
        return self.strength / 100 * (1 + 0.005 * self.strength) * 1000 / Mw.hcl

    @property
    def cya_per_fc(self) -> float:
        return {"dichlor": Mw.cya / (2 * Mw.cl2), "trichlor": Mw.cya / (3 * Mw.cl2)}.get(self.kind, 0)

    @property
    def ch_per_fc(self) -> float:
        return Mw.caco3 / (2 * Mw.cl2) if self.kind == "cal_hypo" else 0

    def freshness(self, age_days: float | None, kept_hot: bool = False) -> float:
        """Share of the label strength left in trade liquid chlorine after age_days on the shelf."""
        if self.kind != "liquid_chlorine" or not age_days or age_days <= 0:
            return 1
        return 0.5 ** (age_days / (HOT_HALF_LIFE_DAYS if kept_hot else HALF_LIFE_DAYS))


PRESETS = [
    Product("lc10", "Liquid chlorine 10%", "liquid_chlorine", 10),
    Product("lc125", "Liquid chlorine 12.5%", "liquid_chlorine", 12.5),
    Product("bl6", "Bleach 6%", "bleach", 6),
    Product("bl825", "Bleach 8.25%", "bleach", 8.25),
    Product("ch65", "Cal-hypo 65%", "cal_hypo", 65),
    Product("ch73", "Cal-hypo 73%", "cal_hypo", 73),
    Product("dichlor", "Dichlor 56%", "dichlor", 56),
    Product("trichlor", "Trichlor 90%", "trichlor", 90),
    Product("ma3145", "Muriatic acid 31.45%", "muriatic_acid", 31.45),
    Product("ma145", "Muriatic acid 14.5%", "muriatic_acid", 14.5),
    Product("dry", "Dry acid 93.2%", "dry_acid", 93.2),
    Product("borax", "Borax", "borax", 99.5),
    Product("soda", "Soda ash", "soda_ash", 99),
    Product("bicarb", "Baking soda", "baking_soda", 100),
    Product("cacl77", "Calcium chloride 77% (flake)", "calcium_chloride", 77),
    Product("cacl94", "Calcium chloride 94%", "calcium_chloride", 94),
    Product("cya", "Stabilizer (granular)", "stabilizer", 99),
    Product("salt", "Pool salt", "salt", 99),
]
PRESET = {p.id: p for p in PRESETS}
TYPICAL = {}
for _p in PRESETS:
    TYPICAL.setdefault(_p.kind, _p)
DEFAULT_FOR = {"chlorine": PRESET["lc10"], "acid": PRESET["ma3145"], "ph_up": PRESET["borax"],
               "alkalinity": PRESET["bicarb"], "calcium": PRESET["cacl77"], "stabilizer": PRESET["cya"],
               "salt": PRESET["salt"]}

KIND_NAMES = {"liquid_chlorine": "Liquid chlorine", "bleach": "Bleach", "cal_hypo": "Cal-hypo", "dichlor": "Dichlor",
              "trichlor": "Trichlor", "muriatic_acid": "Muriatic acid", "dry_acid": "Dry acid", "soda_ash": "Soda ash",
              "borax": "Borax", "baking_soda": "Baking soda", "calcium_chloride": "Calcium chloride",
              "stabilizer": "Stabilizer (CYA)", "salt": "Pool salt"}


def product_of(kind: str, strength: float | None) -> Product:
    if strength is None:
        return TYPICAL[kind]
    return Product("own", f"{KIND_NAMES[kind]} {strength:g}%", kind, strength)


# --- dosing.dart --------------------------------------------------------------------------------------------------
def _ppm(v: float) -> str:
    s = f"{v:.1f}"
    return s[:-2] if s.endswith(".0") else s


@dataclass
class Dose:
    role: str
    product: Product
    amount: float  # grams for dry products, millilitres for liquids
    param: str
    from_: float
    to: float
    effects: list[str] = field(default_factory=list)
    freshness: float = 1


@dataclass
class Advice:
    severity: str  # info, warn, bad
    title: str
    body: str


@dataclass
class Plan:
    doses: list[Dose]
    advice: list[Advice]
    fc_levels: FcLevels
    fc_target: float
    slam: bool
    levels: dict[str, str]
    csi_now: float | None
    csi_after: float | None
    lsi_now: float | None
    lsi_after: float | None
    cya_used: float


# Above this much free chlorine the phenol red pH test reads higher than the water is, and acid goes in that the pool
# does not need. Taylor's Pool & Spa Water Chemistry booklet as quoted in TFP's wiki, "PH" (read 2026-12-13).
PH_TEST_FC_LIMIT = 10.0


def make_plan(reading: dict[str, float], litres: float, surface: str, sanitizer: str, targets: Targets,
              products: dict[str, Product], slam: bool = False, fill_ch: float = 0,
              standard: Standard = Standard("tfp"), chlorine_age_days: float | None = None,
              chlorine_kept_hot: bool = False) -> Plan:
    """makePlan from dosing.dart: levels, doses in the order to add them, advice, CSI/LSI now and after."""
    doses: list[Dose] = []
    advice: list[Advice] = []
    levels: dict[str, str] = {}
    r = reading.get
    product_for = lambda role: products.get(role) or DEFAULT_FOR[role]  # noqa: E731

    cya_used = r("cya") if r("cya") is not None else targets.cya
    fc = standard.fc(cya_used, sanitizer)
    fc_target = fc.slam if slam else (targets.fc if targets.fc is not None else fc.usual)
    if r("cya") is None:
        advice.append(Advice("info", "Test CYA", "Chlorine targets depend on stabilizer. They use this pool's CYA "
                                                 "target until you enter a CYA reading."))

    # Levels
    if (v := r("fc")) is not None:
        levels["fc"] = ("very_low" if v < fc.min else "low" if v < fc.target_low else "very_high" if v > fc.slam
                        else "high" if v > fc.target_high else "ok")
    if (v := r("cc")) is not None:
        levels["cc"] = "very_high" if v > TfpLevels.cc else "ok"

    def rng(p: str, rg: Range):
        v = r(p)
        if v is None:
            return
        levels[p] = ("very_low" if v < rg.min else "low" if v < rg.ideal_low else "very_high" if v > rg.max
                     else "high" if v > rg.ideal_high else "ok")

    rng("ph", standard.ph)
    rng("ta", standard.ta)
    rng("ch", standard.ch(surface))
    rng("cya", standard.cya(sanitizer))
    if r("salt") is not None and sanitizer == "swg":
        rng("salt", Range(targets.salt - 400, targets.salt - 200, targets.salt + 400, targets.salt + 1000))

    grams = lambda mg_per_l: mg_per_l * litres / 1000  # noqa: E731
    share = lambda p: p.strength / 100  # noqa: E731

    # Acid/base: TA first, then pH on the water baking soda leaves
    ph0, ta0 = r("ph"), r("ta")
    ph_after, ta_after = ph0, ta0
    ph_suspect = ph0 is not None and ph0 > standard.ph.ideal_high and (r("fc") or 0) > PH_TEST_FC_LIMIT
    if ph0 is not None and ta0 is not None:
        w = Water.from_test(ph0, ta0, r("cya") or 0, r("borates") or 0)
        if ta0 < standard.ta.min and targets.ta > ta0:
            p = product_for("alkalinity")
            mmol = (targets.ta - ta0) / Mw.caco3_eq
            w = w.add_bicarbonate(mmol)
            doses.append(Dose("alkalinity", p, grams(mmol * Mw.nahco3) / share(p), "ta", ta0, targets.ta,
                              [f"pH ≈ {w.ph:.1f} after", "Add in small portions and retest after 30 min"]))
        ph = w.ph
        target = targets.ph
        if ph > standard.ph.ideal_high and target < ph:
            p = product_for("acid")
            mmol = w.acid_to(target)
            after = w.add_acid(mmol)
            amount = mmol * litres / p.acid_molar if p.kind == "muriatic_acid" else grams(mmol * Mw.nahso4) / share(p)
            effects = [f"TA ≈ {_ri(after.ta_ppm)} after"]
            if ph_suspect:
                effects.insert(0, "Retest pH first: above 10 ppm FC the test reads high")
            if p.kind == "dry_acid" and (surface == "plaster" or sanitizer == "swg"):
                effects.append("TFP advises muriatic over dry acid here: sulfates can harm plaster and SWG metal")
            doses.append(Dose("acid", p, amount, "ph", ph, target, effects))
            w = after
        elif ph < standard.ph.min and target > ph:
            p = product_for("ph_up")
            borax = p.kind == "borax"
            mmol = w.borax_to(target) if borax else w.carbonate_to(target)
            after = w.add_borax(mmol) if borax else w.add_carbonate(mmol)
            effects = [f"TA ≈ {_ri(after.ta_ppm)} after"]
            if borax:
                effects.append(f"Borates +{_ri(4 * mmol * Mw.boron)} ppm")
            doses.append(Dose("ph_up", p, grams(mmol * (Mw.borax if borax else Mw.na2co3)) / share(p), "ph", ph,
                              target, effects))
            w = after
        ph_after, ta_after = w.ph, w.ta_ppm
        if ta0 > standard.ta.max:
            advice.append(Advice("info", f"TA is high ({_ri(ta0)})",
                                 "High TA won't harm the pool, it just makes pH rise faster. To lower it: add acid to "
                                 "bring pH to 7.2, then aerate (fountains, jets, spa spillover) to raise pH without "
                                 f"acid. Repeat until TA reaches {_ri(standard.ta.ideal_high)}."))
    elif ph0 is not None and (ph0 > standard.ph.ideal_high or ph0 < standard.ph.min):
        advice.append(Advice("warn", "Enter TA to dose pH",
                             "How much acid or base pH needs depends on total alkalinity."))

    if ph_suspect:
        acid = any(d.role == "acid" for d in doses)
        advice.append(Advice("bad" if acid else "warn", f"pH may read too high at FC {_ppm(r('fc'))}",
                             "Above 10 ppm of chlorine the pH drop test (phenol red) turns darker and reads higher "
                             "than the water really is, so acid can go in that the pool does not need. At FC 10–15, "
                             "repeat the test and read the colour within 10–15 seconds. Above that, wait until FC is "
                             "under 10 and test pH again before adding acid."))

    temp = r("temp_c") if r("temp_c") is not None else DEFAULT_TEMP_C

    def index(f, ph, ta, ch, cya):
        if ph is None or ta is None or ch is None:
            return None
        return f(ph, ta, ch, cya or 0, r("salt") or 0, r("borates") or 0, temp)

    # Calcium
    ch_final = r("ch")
    if (ch := r("ch")) is not None:
        csi_kept = index(csi, ph_after, ta_after, ch, r("cya"))
        needed = ch < standard.ch(surface).min or (csi_kept is not None and csi_kept < -0.3)
        if levels.get("ch") == "low" and not needed and csi_kept is not None:
            levels["ch"] = "ok"
        if targets.ch > 0 and ch < targets.ch - 50 and needed:
            p = product_for("calcium")
            doses.append(Dose("calcium", p, grams((targets.ch - ch) / Mw.caco3 * Mw.cacl2) / share(p), "ch", ch,
                              targets.ch, ["Dissolve in a bucket of pool water first; it gets hot"]))
            ch_final = targets.ch
        elif ch > standard.ch(surface).max:
            target = standard.ch(surface).ideal_high
            s = replace_share(ch, target, fill_ch)
            advice.append(Advice(
                "warn", f"CH is high ({_ri(ch)})",
                "Your fill water has more calcium than the target, so replacing water won't help. Keep pH and TA on "
                "the low side to avoid scale." if s is None else
                f"Only water replacement lowers calcium: replace about {_ri(s * 100)}% of the water to get to "
                f"{_ri(target)}. Meanwhile keep pH and TA low to avoid scale."))

    # Stabilizer
    cya_final = r("cya")
    if (cya := r("cya")) is not None:
        rg = standard.cya(sanitizer)
        if cya < targets.cya - 5:
            p = product_for("stabilizer")
            doses.append(Dose("stabilizer", p, grams(targets.cya - cya) / share(p), "cya", cya, targets.cya,
                              ["Dissolves slowly: put it in a sock in front of a return or in the skimmer basket",
                               "Retest in 7 days before adding more"]))
            cya_final = targets.cya
        elif cya > rg.max:
            s = replace_share(cya, rg.ideal_high)
            if s is not None:
                advice.append(Advice(
                    "warn", f"CYA is high ({_ri(cya)})",
                    f"Only water replacement lowers CYA: replace about {_ri(s * 100)}% of the water to get to "
                    f"{_ri(rg.ideal_high)}. Until then keep FC at the chart level for CYA {_ri(cya)}."))

    # Salt (salt water generator pools)
    if (salt := r("salt")) is not None and sanitizer == "swg":
        if salt < targets.salt - 200:
            p = product_for("salt")
            doses.append(Dose("salt", p, grams(targets.salt - salt) / share(p), "salt", salt, targets.salt,
                              ["Pour around the deep end, brush, run the pump; SWG off for 24 h while it dissolves"]))
        elif salt > targets.salt + 1000:
            s = replace_share(salt, targets.salt)
            if s is not None:
                advice.append(Advice("warn", f"Salt is high ({_ri(salt)})",
                                     f"Replace about {_ri(s * 100)}% of the water to get back to "
                                     f"{_ri(targets.salt)} ppm."))

    # Chlorine
    if (v := r("fc")) is not None:
        gap = fc_target - v
        dose = gap > 0.1 if slam else gap > 0.5 and (sanitizer != "swg" or v < fc.min)
        if dose:
            p = product_for("chlorine")
            g_cl2 = grams(gap)
            fresh = p.freshness(chlorine_age_days, chlorine_kept_hot)
            amount = g_cl2 / (p.chlorine_grams_per_litre * fresh) * 1000 if p.liquid else g_cl2 / share(p)
            cya_up = p.cya_per_fc * gap
            ch_up = p.ch_per_fc * gap
            if cya_up > 0:
                cya_final = (cya_final if cya_final is not None else (r("cya") or 0)) + cya_up
            if ch_up > 0 and ch_final is not None:
                ch_final += ch_up
            effects = []
            if fresh < 0.97:
                effects.append(f"This jug is about {_ppm(p.strength * fresh)}% by now, not {_ppm(p.strength)}%: "
                               "the dose makes up for it")
            if cya_up >= 0.5:
                effects.append(f"CYA +{cya_up:.{1 if cya_up < 10 else 0}f} ppm")
            if ch_up >= 0.5:
                effects.append(f"CH +{ch_up:.{1 if ch_up < 10 else 0}f} ppm")
            if slam:
                effects.append(f"Hold FC at {_ppm(fc_target)}: retest and top up every few hours")
            doses.append(Dose("chlorine", p, amount, "fc", v, fc_target, effects, fresh))
        if sanitizer == "swg" and not slam and fc.min <= v < fc.target_low:
            advice.append(Advice("info", "Raise SWG output",
                                 f"FC is under the {_ppm(fc.target_low)}–{_ppm(fc.target_high)} target for CYA "
                                 f"{_ri(cya_used)}. Raise the generator's output % or pump run time."))
        tfp_min = fc_levels(cya_used, sanitizer).min
        if standard.approach == "store" and not slam and fc.min <= v < tfp_min:
            advice.append(Advice("info", "Fine by store numbers, low by TFP's",
                                 f"TFP would keep FC at least {_ppm(tfp_min)} ppm at CYA {_ri(cya_used)}. If algae "
                                 "keeps coming back, that is why."))
        if v < fc.min and not slam:
            advice.append(Advice("bad", "FC below minimum",
                                 f"Under {_ppm(fc.min)} ppm at CYA {_ri(cya_used)} algae can start. Add chlorine "
                                 "now."))
        if v > fc.slam and not slam:
            advice.append(Advice("warn", "FC above SLAM level",
                                 f"Add no chlorine. FC up to {_ppm(fc.slam)} is safe for swimmers at CYA "
                                 f"{_ri(cya_used)}; wait for it to come down before swimming."))
    if not slam:
        cc = r("cc")
        fc_low = r("fc") is not None and r("fc") < fc.min
        if (cc is not None and cc > TfpLevels.cc) or fc_low:
            advice.append(Advice(
                "bad", f"CC is {_ppm(cc)}" if cc is not None and cc > TfpLevels.cc else "Algae risk",
                "If the water is cloudy or green, or loses more than 1 ppm FC overnight, SLAM: raise FC to "
                f"{_ppm(fc.slam)} and hold it until CC is 0.5 or less, the overnight loss is 1 ppm or less, and the "
                "water is clear."))
    if fc.off_chart:
        advice.append(Advice("warn", "CYA is off the chart", "Above 100 ppm CYA the chlorine levels are "
                                                             "extrapolated. Replace water to bring CYA down."))

    # Balance
    csi_now = index(csi, ph0, ta0, r("ch"), r("cya"))
    changed = bool(doses)
    csi_after = index(csi, ph_after, ta_after, ch_final, cya_final) if changed else None
    lsi_now = index(lsi, ph0, ta0, r("ch"), r("cya"))
    lsi_after = index(lsi, ph_after, ta_after, ch_final, cya_final) if changed else None
    bal = csi_after if csi_after is not None else csi_now
    if bal is not None and surface == "plaster":
        if bal < -0.3:
            advice.append(Advice("warn", "Water is aggressive", "CSI below −0.3 slowly etches plaster and grout. "
                                                                "Raise CH, or keep pH and TA at the high end of their "
                                                                "range."))
        elif bal > 0.3:
            advice.append(Advice("warn", "Scaling risk", "CSI above +0.3 can leave scale and cloud the water. Lower "
                                                         "pH or TA."))

    return Plan(doses, advice, fc, fc_target, slam, levels, csi_now, csi_after, lsi_now, lsi_after, cya_used)


# --- pool_edit_screen.dart poolLitres -----------------------------------------------------------------------------
def pool_litres(shape: str, length_m: float, width_m: float, avg_depth_m: float) -> float:
    """TFP Pool Math's shapes: rectangle L×W, round π/4·D², oval L×W − (1 − π/4)·min(L, W)²; × average depth."""
    if shape == "rectangle":
        area = length_m * width_m
    elif shape == "round":
        area = math.pi / 4 * length_m * length_m
    else:
        area = length_m * width_m - (1 - math.pi / 4) * min(length_m, width_m) ** 2
    return area * avg_depth_m * 1000


# --- units.dart fmtAmount -----------------------------------------------------------------------------------------
def _num(v: float, digits: int = 1) -> str:
    s = f"{v:.{digits}f}"
    if digits > 0 and "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def _int(v: float) -> str:
    return f"{_round_half_up(v):,.0f}"


def _measure(v: float) -> str:
    return _num(v, 1) if v < 9.95 else _int(v)


def fmt_amount(amount: float, liquid: bool, metric: bool) -> str:
    """The amount as the app shows it: mL/L or g/kg; fl oz/gal or oz/lb."""
    if liquid:
        if metric:
            if amount < 1000:
                return f"{_measure(amount) if amount < 100 else _int(_round_half_up(amount / 5) * 5)} mL"
            lit = amount / 1000
            return f"{_num(lit, 2 if lit < 10 else 1)} L"
        fl = amount / ML_PER_FL_OZ
        if fl < 128:
            return f"{_measure(fl)} fl oz" + (f" ({_num(fl / 128, 2)} gal)" if fl >= 32 else "")
        gal = fl / 128
        return f"{_num(gal, 2 if gal < 10 else 1)} gal ({_int(fl)} fl oz)"
    if metric:
        if amount < 1000:
            return f"{_measure(amount)} g"
        kg = amount / 1000
        return f"{_num(kg, 2 if kg < 10 else 1)} kg"
    oz = amount / G_PER_OZ
    if oz < 16:
        return f"{_measure(oz)} oz"
    lb = oz / 16
    return f"{_num(lb, 1 if lb < 100 else 0)} lb" + (f" ({_int(oz)} oz)" if lb < 10 else "")
