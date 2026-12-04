"""PoolPro MCP: pool chemical dosing and water balance as a read-only MCP server (Python MCP SDK 2.x).

    pip install -r requirements.txt && python server.py      # http://127.0.0.1:8000/mcp
    python server.py --stdio                                 # for Claude Desktop, Cursor and other local clients
The Dre Dev MCP host imports this package next to the other apps' servers and mounts build_app() at /poolpro.

Pure arithmetic on the user's numbers: nothing is stored, nothing is logged with the inputs, nothing is sent anywhere.
"""
import os
import sys
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import core as c
from .links import AppLinks, WEBSITE_URL, app_links

MAX_VOLUME = 10_000_000  # litres or gallons: far above any pool, low enough that no call can strain the server
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _ro(title: str) -> ToolAnnotations:
    """READ_ONLY with the tool's title: directories (Claude's) read annotations.title."""
    return READ_ONLY.model_copy(update={"title": title})
SAFETY = ("Pool chemicals are hazardous. Add one chemical at a time to the pool water with the pump running, never "
          "mix chlorine and acid (it releases chlorine gas), always add chemical to water and never water to "
          "chemical, wear gloves and eye protection, and follow the product label. Doses are estimates: add in "
          "portions, wait for the water to circulate, and retest before adding more.")

Kind = Literal["liquid_chlorine", "bleach", "cal_hypo", "dichlor", "trichlor", "muriatic_acid", "dry_acid",
               "soda_ash", "borax", "baking_soda", "calcium_chloride", "stabilizer", "salt"]
Units = Literal["us", "metric"]
Sanitizer = Literal["liquid", "swg", "tablets"]
Surface = Literal["plaster", "vinyl", "fiberglass"]
Approach = Literal["tfp", "store"]

server = MCPServer(
    name="poolpro",
    title="PoolPro: Pool Chemical Calculator",
    version="0.1.0",
    website_url=WEBSITE_URL,
    instructions=(
        "Swimming pool water chemistry from a test kit reading: how much liquid chlorine, bleach, cal-hypo, "
        "dichlor, trichlor, muriatic acid, dry acid, soda ash, borax, baking soda, calcium chloride, stabilizer "
        "(CYA) and salt to add, in the order to add them, with free chlorine targets from TFP's FC/CYA chart, the "
        "CSI and LSI water balance, and pool volume from its shape. Ask for the pool volume (or its size) and the "
        "readings before dosing; without CYA the chlorine target uses the pool's CYA target, and without TA no pH "
        "dose can be worked out, so ask for those when they matter. Give amounts with their unit and the product "
        "strength they assume, any advice, and the safety note: never mix chlorine and acid, add one chemical at a "
        "time, and retest. Doses are estimates from average chemistry; the product label and a retest decide."
    ),
)


def _r(x: float | None, d: int = 2) -> float | None:
    return None if x is None else round(x, d)


class ProductIn(BaseModel):
    kind: Kind = Field(description="liquid_chlorine (trade %, 10 or 12.5), bleach (% sodium hypochlorite, 6 or "
                                   "8.25), cal_hypo, dichlor, trichlor, muriatic_acid (% HCl, 31.45 or 14.5), "
                                   "dry_acid (sodium bisulfate), soda_ash, borax, baking_soda, calcium_chloride, "
                                   "stabilizer (cyanuric acid), salt")
    strength_percent: float | None = Field(None, gt=0, le=100, allow_inf_nan=False,
                                           description="Strength on the label, %; empty = the usual product")


class DoseOut(BaseModel):
    step: int
    role: str = Field(description="chlorine, acid, ph_up, alkalinity, calcium, stabilizer or salt")
    product: str
    label_strength_percent: float
    how_much: str = Field(description="The amount to measure, in the chosen units, rounded as a measuring cup can")
    amount_metric: float
    metric_unit: Literal["mL", "g"]
    amount_us: float
    us_unit: Literal["fl oz", "oz"]
    raises: str = Field(description="The reading this dose changes: fc, ph, ta, ch, cya or salt")
    from_value: float
    to_value: float
    effects: list[str] = Field(description="Side effects and how to add it")


class AdviceOut(BaseModel):
    severity: Literal["info", "warn", "bad"]
    title: str
    body: str


class FcOut(BaseModel):
    minimum_ppm: float
    target_low_ppm: float
    target_high_ppm: float
    slam_ppm: float
    off_chart: bool


class DosePlan(BaseModel):
    units: str
    pool_litres: float
    pool_gallons: float
    doses: list[DoseOut] = Field(description="In the order to add them, each worked out on the water the one before "
                                             "it leaves")
    advice: list[AdviceOut]
    levels: dict[str, str] = Field(description="Each reading against the chosen standard: very_low, low, ok, high, "
                                               "very_high")
    free_chlorine_levels: FcOut
    fc_target_ppm: float
    cya_used_ppm: float
    csi_now: float | None
    csi_after: float | None
    lsi_now: float | None
    lsi_after: float | None
    safety: str
    method: str
    more: AppLinks


def _litres(volume: float, units: str) -> float:
    return volume * c.LITRES_PER_GALLON if units == "us" else volume


def _temp_c(temperature: float | None, units: str) -> float | None:
    if temperature is None:
        return None
    return (temperature - 32) * 5 / 9 if units == "us" else temperature


@server.tool(title="Pool chemical doses from a water test", annotations=_ro("Pool chemical doses from a water test"))
def plan_pool_chemical_doses(
    pool_volume: float = Field(gt=0, le=MAX_VOLUME, allow_inf_nan=False,
                               description="Pool volume in US gallons (units=us) or litres (units=metric)"),
    units: Units = Field("us", description="us: gallons, °F, fl oz and oz; metric: litres, °C, mL and g"),
    free_chlorine: float | None = Field(None, ge=0, le=100, allow_inf_nan=False, description="FC, ppm"),
    combined_chlorine: float | None = Field(None, ge=0, le=50, allow_inf_nan=False, description="CC, ppm"),
    ph: float | None = Field(None, ge=4, le=11, allow_inf_nan=False),
    total_alkalinity: float | None = Field(None, ge=0, le=1000, allow_inf_nan=False, description="TA, ppm"),
    calcium_hardness: float | None = Field(None, ge=0, le=5000, allow_inf_nan=False, description="CH, ppm"),
    cyanuric_acid: float | None = Field(None, ge=0, le=500, allow_inf_nan=False,
                                        description="CYA (stabilizer, conditioner), ppm"),
    salt: float | None = Field(None, ge=0, le=50000, allow_inf_nan=False, description="ppm, salt water pools"),
    borates: float | None = Field(None, ge=0, le=200, allow_inf_nan=False, description="ppm as boron"),
    water_temperature: float | None = Field(None, ge=-5, le=130, allow_inf_nan=False,
                                            description="°F (units=us) or °C (metric); 80 °F when not given"),
    sanitizer: Sanitizer = Field("liquid", description="liquid: liquid chlorine or bleach; swg: salt water "
                                                       "chlorine generator; tablets: trichlor"),
    surface: Surface = "plaster",
    approach: Approach = Field("tfp", description="tfp: Trouble Free Pool levels, chlorine tied to CYA; store: "
                                                  "pool-store / health-code levels, FC 1.5–3 ppm at any CYA"),
    products: list[ProductIn] = Field(default_factory=list, max_length=7,
                                      description="The user's own products, one per job; any job not listed uses "
                                                  "liquid chlorine 10 %, muriatic acid 31.45 %, borax, baking soda, "
                                                  "calcium chloride 77 % flake, granular stabilizer, pool salt"),
    target_fc: float | None = Field(None, gt=0, le=50, allow_inf_nan=False,
                                    description="Empty = top of the FC/CYA chart range (bottom for SWG)"),
    target_ph: float | None = Field(None, ge=6.8, le=8.2, allow_inf_nan=False, description="Default 7.5"),
    target_ta: float | None = Field(None, ge=0, le=500, allow_inf_nan=False, description="Default 70 (store 100)"),
    target_ch: float | None = Field(None, ge=0, le=1000, allow_inf_nan=False,
                                    description="Default 350 plaster (store 300), 0 vinyl (never dosed)"),
    target_cya: float | None = Field(None, ge=0, le=150, allow_inf_nan=False, description="Default 40, salt pool 70"),
    target_salt: float | None = Field(None, ge=500, le=10000, allow_inf_nan=False, description="Default 3,200 ppm"),
    slam: bool = Field(False, description="SLAM (shock) mode: chlorine to TFP's SLAM level for the CYA"),
    fill_water_calcium: float = Field(0, ge=0, le=2000, allow_inf_nan=False,
                                      description="CH of the fill water, ppm, for the drain-and-refill share"),
    liquid_chlorine_age_days: float | None = Field(None, ge=0, le=3650, allow_inf_nan=False,
                                                   description="Days since the liquid chlorine jug was bought"),
    chlorine_stored_hot: bool = Field(False, description="Jug kept somewhere hot (about 35 °C / 95 °F)"),
) -> DosePlan:
    """How much pool chemical to add after a water test: liquid chlorine, bleach, cal-hypo, dichlor or trichlor to
    raise free chlorine (FC); muriatic acid or dry acid to lower pH; soda ash or borax to raise pH; baking soda to
    raise total alkalinity (TA); calcium chloride for calcium hardness (CH); stabilizer for cyanuric acid (CYA); and
    salt for a salt water chlorine generator (SWG). Doses come in the order to add them, each worked out on the water
    the one before it leaves (baking soda nudges pH up, acid lowers TA), for the strength on the user's own label.
    ppm × litres ÷ 1000 = grams of pure chemical; pH doses from a carbonate model that counts TA, CYA and borates;
    chlorine targets from TFP's FC/CYA chart (or pool-store levels); CSI and LSI before and after. Checked against
    TFP Pool Math."""
    litres = _litres(pool_volume, units)
    std = c.Standard(approach)
    t0 = std.defaults(surface, sanitizer)
    targets = c.Targets(
        ph=target_ph if target_ph is not None else t0.ph,
        ta=target_ta if target_ta is not None else t0.ta,
        ch=target_ch if target_ch is not None else t0.ch,
        cya=target_cya if target_cya is not None else t0.cya,
        salt=target_salt if target_salt is not None else t0.salt,
        fc=target_fc if target_fc is not None else t0.fc,
    )
    chosen: dict[str, c.Product] = {}
    for p in products:
        role = c.KIND_ROLE[p.kind]
        if role in chosen:
            raise ToolError(f"Two products for the same job ({role}): give one per job.")
        lo, hi = c.STRENGTH_RANGE[p.kind]
        if p.strength_percent is not None and not lo <= p.strength_percent <= hi:
            hint = (f" Did you mean {p.strength_percent * 10:g} %?" if p.kind in ("liquid_chlorine", "bleach")
                    and lo <= p.strength_percent * 10 <= hi else "")
            raise ToolError(f"{c.KIND_NAMES[p.kind]} is sold at {lo:g}–{hi:g} %: check the label "
                            f"(got {p.strength_percent:g} %).{hint}")
        chosen[role] = c.product_of(p.kind, p.strength_percent)
    reading = {k: v for k, v in {
        "fc": free_chlorine, "cc": combined_chlorine, "ph": ph, "ta": total_alkalinity, "ch": calcium_hardness,
        "cya": cyanuric_acid, "salt": salt, "borates": borates, "temp_c": _temp_c(water_temperature, units),
    }.items() if v is not None}
    if not any(k in reading for k in ("fc", "cc", "ph", "ta", "ch", "cya", "salt")):
        raise ToolError("Give at least one test reading: free_chlorine, ph, total_alkalinity, calcium_hardness, "
                        "cyanuric_acid or salt.")
    plan = c.make_plan(reading, litres, surface, sanitizer, targets, chosen, slam=slam, fill_ch=fill_water_calcium,
                       standard=std, chlorine_age_days=liquid_chlorine_age_days,
                       chlorine_kept_hot=chlorine_stored_hot)
    metric = units == "metric"
    doses = [DoseOut(
        step=i + 1, role=d.role, product=d.product.name, label_strength_percent=d.product.strength,
        how_much=c.fmt_amount(d.amount, d.product.liquid, metric),
        amount_metric=round(d.amount, 1), metric_unit="mL" if d.product.liquid else "g",
        amount_us=round(d.amount / (c.ML_PER_FL_OZ if d.product.liquid else c.G_PER_OZ), 2),
        us_unit="fl oz" if d.product.liquid else "oz",
        raises=d.param, from_value=round(d.from_, 2), to_value=round(d.to, 2), effects=d.effects,
    ) for i, d in enumerate(plan.doses)]
    f = plan.fc_levels
    return DosePlan(
        units=units, pool_litres=round(litres, 1), pool_gallons=round(litres / c.LITRES_PER_GALLON, 1),
        doses=doses,
        advice=[AdviceOut(severity=a.severity, title=a.title, body=a.body) for a in plan.advice],
        levels=plan.levels,
        free_chlorine_levels=FcOut(minimum_ppm=f.min, target_low_ppm=f.target_low, target_high_ppm=f.target_high,
                                   slam_ppm=f.slam, off_chart=f.off_chart),
        fc_target_ppm=plan.fc_target, cya_used_ppm=plan.cya_used,
        csi_now=_r(plan.csi_now), csi_after=_r(plan.csi_after), lsi_now=_r(plan.lsi_now),
        lsi_after=_r(plan.lsi_after),
        safety=SAFETY,
        method="TFP Pool Math chemistry: ppm × litres ÷ 1000 g of pure chemical ÷ label strength; liquid chlorine "
               "by trade % (g Cl2 per 100 mL), bleach by weight % with density, muriatic acid by molarity (CRC "
               "densities). pH doses from a carbonate alkalinity model with CYA and borates; TA dosed before pH. FC "
               "targets from TFP's FC/CYA chart (CYA rounded up to the next 10). CSI: Chem Geek / TFP; LSI: Carrier.",
        more=app_links("dose"),
    )


class IndexOut(BaseModel):
    value: float | None
    state: Literal["corrosive", "balanced", "scaling"] | None


class BalanceResult(BaseModel):
    csi: IndexOut = Field(description="Calcite Saturation Index, TFP / Chem Geek")
    lsi: IndexOut = Field(description="Langelier Saturation Index, Carrier's formula")
    carbonate_alkalinity_ppm: float = Field(description="TA minus the CYA and borate share at this pH")
    temperature_c: float
    advice: list[str]
    method: str
    more: AppLinks


@server.tool(title="Pool water balance: CSI and LSI", annotations=_ro("Pool water balance: CSI and LSI"))
def calculate_pool_water_balance(
    ph: float = Field(ge=4, le=11, allow_inf_nan=False),
    total_alkalinity: float = Field(ge=0, le=1000, allow_inf_nan=False, description="TA, ppm"),
    calcium_hardness: float = Field(gt=0, le=5000, allow_inf_nan=False, description="CH, ppm"),
    cyanuric_acid: float = Field(0, ge=0, le=500, allow_inf_nan=False, description="CYA, ppm"),
    salt: float = Field(0, ge=0, le=50000, allow_inf_nan=False, description="ppm (0 when not a salt pool)"),
    borates: float = Field(0, ge=0, le=200, allow_inf_nan=False, description="ppm as boron"),
    water_temperature: float | None = Field(None, ge=-5, le=130, allow_inf_nan=False,
                                            description="°F (units=us) or °C (metric); 80 °F when not given"),
    units: Units = "us",
) -> BalanceResult:
    """Calcium saturation of pool water: the Calcite Saturation Index (CSI) as TFP Pool Math computes it (Chem Geek's
    formula with carbonate alkalinity corrected for CYA and borates, ionic strength from CH, TA and salt) and the
    Langelier Saturation Index (LSI, Carrier's formula, pHs = (9.3 + A + B) − (C + D)). −0.3 to +0.3 is balanced;
    below is corrosive (etches plaster and grout), above is scaling (scale, cloudy water)."""
    temp = _temp_c(water_temperature, units)
    temp = c.DEFAULT_TEMP_C if temp is None else temp
    carb = c.carbonate_alkalinity(ph, total_alkalinity, cyanuric_acid, borates)
    ci = c.csi(ph, total_alkalinity, calcium_hardness, cyanuric_acid, salt, borates, temp)
    li = c.lsi(ph, total_alkalinity, calcium_hardness, cyanuric_acid, salt, borates, temp)
    if ci is None or li is None:
        raise ToolError("No index: the carbonate alkalinity is 0 or less (TA too low for this CYA and pH). Retest TA.")
    advice = []
    if ci < -0.3:
        advice.append("Water is aggressive: CSI below −0.3 slowly etches plaster and grout. Raise CH, or keep pH and "
                      "TA at the high end of their range.")
    elif ci > 0.3:
        advice.append("Scaling risk: CSI above +0.3 can leave scale and cloud the water. Lower pH or TA.")
    if water_temperature is None:
        advice.append("Temperature not given: 80 °F (26.7 °C) assumed.")
    return BalanceResult(
        csi=IndexOut(value=round(ci, 2), state=c.balance_state(ci)),
        lsi=IndexOut(value=round(li, 2), state=c.balance_state(li)),
        carbonate_alkalinity_ppm=round(carb, 1), temperature_c=round(temp, 1), advice=advice,
        method="CSI = pH − 6.9395 + log CH + log CarbAlk − 2.56·√I/(1 + 1.65·√I) − 1412.5/(T + 273.15); "
               "CarbAlk = TA − 0.38772·CYA/(1 + 10^(6.83 − pH)) − 4.63·borates/(1 + 10^(9.11 − pH)) (Chem Geek, TFP "
               "thread 19688). LSI: Carrier, TDS 1,000 ppm or the salt reading if higher.",
        more=app_links("balance"),
    )


class RangeOut(BaseModel):
    minimum: float
    ideal_low: float
    ideal_high: float
    maximum: float


class ChlorineTargets(BaseModel):
    cyanuric_acid_ppm: float
    chart_row_cya: int = Field(description="The CYA row read: the reading rounded up to the next 10, 20 to 100")
    free_chlorine: FcOut
    daily_fc_target_ppm: float = Field(description="What a chlorine dose tops up to: top of the range, or the "
                                                   "bottom for a salt water generator that keeps making chlorine")
    combined_chlorine_max_ppm: float
    ph: RangeOut
    total_alkalinity_ppm: RangeOut
    calcium_hardness_ppm: RangeOut
    cyanuric_acid_range_ppm: RangeOut
    salt_target_ppm: float | None
    source: str
    more: AppLinks


def _range(r: c.Range) -> RangeOut:
    return RangeOut(minimum=r.min, ideal_low=r.ideal_low, ideal_high=r.ideal_high, maximum=r.max)


@server.tool(title="Free chlorine level for your CYA and ideal pool levels", annotations=_ro("Free chlorine level for your CYA and ideal pool levels"))
def get_pool_chlorine_targets(
    cyanuric_acid: float = Field(ge=0, le=500, allow_inf_nan=False, description="CYA (stabilizer), ppm"),
    sanitizer: Sanitizer = "liquid",
    surface: Surface = "plaster",
    approach: Approach = "tfp",
) -> ChlorineTargets:
    """What free chlorine (FC) a pool needs at its cyanuric acid (CYA, stabilizer) level: minimum, target range and
    SLAM / shock level from TFP's "Free Chlorine and Cyanuric Acid Relationship" chart (CYA rounded up to the next 10;
    above 100 ppm the 100 row is scaled and flagged), separate rows for salt water generators. Also the ideal and
    acceptable pH, total alkalinity, calcium hardness and CYA ranges: TFP Recommended Levels, or pool-store /
    health-code levels (Maryland Department of Health, ANSI/APSP/ICC-11)."""
    std = c.Standard(approach)
    f = std.fc(cyanuric_acid, sanitizer)
    row = min(max(c.math.ceil(cyanuric_acid / 10) * 10, 20), 100)
    return ChlorineTargets(
        cyanuric_acid_ppm=cyanuric_acid, chart_row_cya=row,
        free_chlorine=FcOut(minimum_ppm=f.min, target_low_ppm=f.target_low, target_high_ppm=f.target_high,
                            slam_ppm=f.slam, off_chart=f.off_chart),
        daily_fc_target_ppm=f.usual, combined_chlorine_max_ppm=c.TfpLevels.cc,
        ph=_range(std.ph), total_alkalinity_ppm=_range(std.ta), calcium_hardness_ppm=_range(std.ch(surface)),
        cyanuric_acid_range_ppm=_range(std.cya(sanitizer)),
        salt_target_ppm=3200 if sanitizer == "swg" else None,
        source="TFP 'The Free Chlorine and Cyanuric Acid Relationship' and 'What Are My Ideal Pool Levels?' "
               "(troublefreepool.com, 2026-10-25)" if approach == "tfp" else
               "Maryland Department of Health 'Water Balance Parameters' (2026-11-19), ANSI/APSP/ICC-11, Hayward "
               "AquaRite; SLAM level from TFP",
        more=app_links("chlorine_targets"),
    )


class VolumeResult(BaseModel):
    litres: float
    us_gallons: float
    rounded: str = Field(description="As people say a pool's size: to 100 above 1,000, else to 10")
    average_depth: float
    dimension_unit: str
    formula: str
    more: AppLinks


@server.tool(title="Pool volume in gallons or litres from its shape", annotations=_ro("Pool volume in gallons or litres from its shape"))
def calculate_pool_volume(
    shape: Literal["rectangle", "round", "oval"] = Field(description="Freeform or kidney: use the closest shape"),
    length: float = Field(gt=0, le=1000, allow_inf_nan=False, description="Length, or the diameter of a round pool"),
    width: float | None = Field(None, gt=0, le=1000, allow_inf_nan=False, description="Not for round pools"),
    shallow_depth: float = Field(gt=0, le=50, allow_inf_nan=False),
    deep_depth: float | None = Field(None, gt=0, le=50, allow_inf_nan=False,
                                     description="Empty for a pool of even depth"),
    dimension_unit: Literal["ft", "m"] = "ft",
) -> VolumeResult:
    """How many gallons or litres a swimming pool holds, the way TFP Pool Math works it out: rectangle length ×
    width, round π/4 × diameter², oval length × width − (1 − π/4) × width²; times the average of the shallow and
    deep end depths. 1 ft³ = 7.48 US gal; 1 m³ = 1,000 L. Dose calculators need this volume."""
    if shape != "round" and width is None:
        raise ToolError("A rectangle or oval pool needs width as well as length.")
    k = c.M_PER_FT if dimension_unit == "ft" else 1.0
    deep = deep_depth if deep_depth is not None else shallow_depth
    avg = (shallow_depth + deep) / 2
    litres = c.pool_litres(shape, length * k, (width or length) * k, avg * k)
    gallons = litres / c.LITRES_PER_GALLON
    shown = gallons if dimension_unit == "ft" else litres
    rounded = c._round_half_up(shown / 100) * 100 if shown >= 1000 else c._round_half_up(shown / 10) * 10
    return VolumeResult(
        litres=round(litres, 1), us_gallons=round(gallons, 1),
        rounded=f"{rounded:,.0f} {'gal' if dimension_unit == 'ft' else 'L'}",
        average_depth=round(avg, 3), dimension_unit=dimension_unit,
        formula={"rectangle": "length × width × average depth", "round": "π/4 × diameter² × average depth",
                 "oval": "(length × width − (1 − π/4) × width²) × average depth"}[shape],
        more=app_links("volume"),
    )


# Plain-text routes next to /mcp: the OpenAI domain check and a health check for the proxy and uptime monitors.
from starlette.requests import Request
from starlette.responses import PlainTextResponse


@server.custom_route("/.well-known/openai-apps-challenge", methods=["GET"])
async def openai_apps_challenge(request: Request) -> PlainTextResponse:
    token = os.environ.get("OPENAI_APPS_CHALLENGE", "").strip()
    return PlainTextResponse(token, status_code=200 if token else 404)


@server.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def build_app():
    """PUBLIC_HOST (e.g. mcp.zhukovskyi.space) is the Host the proxy passes; other hosts are refused (DNS rebinding
    protection). Without it only localhost works."""
    from mcp.server.transport_security import TransportSecuritySettings

    port = os.environ.get("PORT", "8000")
    hosts = ["127.0.0.1", f"127.0.0.1:{port}", "localhost", f"localhost:{port}"]
    origins = ["https://chatgpt.com", "https://chat.openai.com", "https://platform.openai.com", "https://claude.ai"]
    origins += [o.strip() for o in os.environ.get("EXTRA_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    public = os.environ.get("PUBLIC_HOST", "").strip()
    if public:
        hosts.append(public)
        origins.append(f"https://{public}")
    security = TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)
    app = server.streamable_http_app(stateless_http=True, json_response=True, transport_security=security,
                                     host=os.environ.get("HOST", "127.0.0.1"),
                                     streamable_http_path=os.environ.get("MCP_PATH", "/mcp"))
    return NoStreamOnGet(app)  # .app is the inner Starlette app; the multi-server host starts its lifespan


class NoStreamOnGet:
    """Stateless JSON server: GET on the MCP path answers 405 at once instead of holding an event stream open."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"].rstrip("/").endswith("/mcp"):
            await PlainTextResponse("MCP endpoint: send JSON-RPC with POST.", status_code=405,
                                    headers={"Allow": "POST"})(scope, receive, send)
            return
        await self.app(scope, receive, send)


def main():
    if "--stdio" in sys.argv:
        server.run("stdio")
    else:
        import uvicorn

        uvicorn.run(build_app(), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")),
                    proxy_headers=True, forwarded_allow_ips="127.0.0.1", access_log=True)
