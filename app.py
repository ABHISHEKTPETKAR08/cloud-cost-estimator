"""Streamlit UI: cloud cost estimator + budget forecaster.   Run:  streamlit run app.py"""
from __future__ import annotations

import json
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from estimator.analysis import parse_scenario, run_analysis
from estimator.calculator import PRICING_MODELS, Usage
from estimator.forecast import ACCOUNT_STATUS, ForecastSettings
from estimator.multicloud import translate_usage
from estimator.pricing import available_providers, load_all_pricing
from estimator.report import (forecast_headline, human, money, pct, segments_sentence, to_csv,
                              to_forecast_csv, to_html, to_json, to_markdown)

st.set_page_config(page_title="Cloud Cost Forecaster", page_icon="☁️", layout="wide")

SCENARIO_DIR = Path(__file__).parent / "scenarios"
STATUS_UI = {"good": (st.success, "✅"), "warning": (st.warning, "⚠️"),
             "critical": (st.error, "🚨"), "none": (st.info, "ℹ️")}

# Validated categorical palette (light / dark steps of the same hues); colour follows the cloud.
try:
    DARK = st.context.theme.type == "dark"
except Exception:  # older Streamlit without st.context.theme
    DARK = False
S1, S2, S3 = ("#338ced", "#e76624", "#00a888") if DARK else ("#257de0", "#f47230", "#00b894")
PCOLOR = {"aws": S1, "azure": S2, "gcp": S3}
PDASH = {"aws": [1, 0], "azure": [7, 4], "gcp": [2, 3]}


@st.cache_data
def get_all_pricing() -> dict:
    return load_all_pricing()


@st.cache_data(show_spinner="Simulating possible futures…")
def cached_analysis(usage_json: str, settings_json: str):
    pricings = get_all_pricing()
    u = Usage.from_dict(json.loads(usage_json))
    s = ForecastSettings.from_dict(json.loads(settings_json))
    return run_analysis(u, pricings[u.provider], s, pricings)


def load_presets() -> dict[str, tuple[Usage, ForecastSettings]]:
    presets = {"Defaults": (Usage(), ForecastSettings())}
    for path in sorted(SCENARIO_DIR.glob("*.json")):
        u, s = parse_scenario(json.loads(path.read_text()))
        presets[u.project_name] = (u, s or ForecastSettings())
    return presets


pricings = get_all_pricing()
names = available_providers()
presets = load_presets()

# ------------------------------------------------------------------ sidebar inputs
with st.sidebar:
    st.header("Your workload")
    preset_name = st.selectbox("Start from a scenario", list(presets))
    preset_usage, preset_fc = presets[preset_name]
    provider = st.selectbox("Cloud provider", list(names), format_func=names.get,
                            index=list(names).index(preset_usage.provider), key=f"provider::{preset_name}")
    pricing = pricings[provider]
    pu = preset_usage
    if provider != pu.provider:  # translate the preset to equivalent services on the chosen cloud
        pu, _ = translate_usage(pu, pricings[pu.provider], pricing)
    p = pu.to_dict()
    k = lambda name: f"{name}::{preset_name}::{provider}"  # new keys per preset/provider so widgets reset

    project = st.text_input("Project name", p["project_name"], key=k("project"))

    with st.expander("💰 Plan & budget", expanded=True):
        plans = pricing["free_tier"]["plans"]
        plan = st.selectbox("Free tier (this month)", list(plans), index=list(plans).index(p["free_tier_plan"]),
                            format_func=lambda x: plans[x]["label"], key=k("plan"),
                            help="Allowances are subtracted from usage before anything is priced.")
        st.caption(plans[plan]["description"])
        budget = st.number_input("Monthly budget ($)", 0.0, value=float(p["monthly_budget"]), step=10.0, key=k("budget"))
        credits = st.number_input("Promotional credit balance ($)", 0.0, value=float(p["credit_balance"]),
                                  step=50.0, key=k("credits"))

    with st.expander("📈 Growth forecast", expanded=True):
        fc_months = st.select_slider("Forecast horizon (months)", [6, 12, 18, 24, 36], value=preset_fc.months,
                                     key=k("fc_months"))
        g_exp = st.slider("Expected traffic growth per month (%)", -10, 30, round(preset_fc.growth_expected * 100),
                          key=k("g_exp"))
        g_lo, g_hi = st.slider("…but it could be anywhere between (%)", -20, 50,
                               (round(preset_fc.growth_low * 100), round(preset_fc.growth_high * 100)), key=k("g_rng"))
        if not g_lo <= g_exp <= g_hi:
            g_lo, g_hi = min(g_lo, g_exp), max(g_hi, g_exp)
            st.caption(f"Range widened to {g_lo}%–{g_hi}% to include the expected growth.")
        vol = st.slider("Random month-to-month swings (±%)", 0, 40, round(preset_fc.volatility * 100), key=k("vol"))
        status = st.radio("Account", list(ACCOUNT_STATUS), index=list(ACCOUNT_STATUS).index(preset_fc.account_status),
                          format_func=ACCOUNT_STATUS.get, key=k("status"),
                          help="Decides which free trials and sign-up credits apply on each cloud in the forecast.")
        scale = st.checkbox("Add servers as traffic grows", preset_fc.scale_servers, key=k("scale"),
                            help="Assumes today's servers can absorb +20% traffic before another is needed.")

    with st.expander("🖥️ Virtual servers"):
        types = list(pricing["compute"]["instances"])
        spec = pricing["compute"]["instances"]
        c_type = st.selectbox("Instance type", types, index=types.index(p["compute_instance_type"]),
                              format_func=lambda t: f"{t}  ({spec[t]['vcpu']} vCPU, {spec[t]['memory_gib']} GiB)",
                              key=k("ctype"))
        c_count = st.number_input("Number of servers", 0, 500, int(p["compute_instance_count"]), key=k("ccount"))
        c_hours = st.slider("Hours each server runs per month", 0, 744, int(p["compute_hours_per_instance"]),
                            key=k("chours"), help="730 = always on. 220 ≈ business hours only.")
        c_models = [m for m in PRICING_MODELS if spec[c_type].get(m) is not None]
        c_model = st.radio("Pricing model", c_models,
                           index=c_models.index(p["compute_pricing_model"]) if p["compute_pricing_model"] in c_models else 0,
                           format_func=PRICING_MODELS.get, horizontal=True, key=k("cmodel"))
        ebs = st.number_input("Server disk storage, total (GB)", 0.0, value=float(p["block_storage_gb"]),
                              step=10.0, key=k("ebs"))

    with st.expander("🗄️ Storage"):
        classes = pricing["object_storage"]["classes"]
        s_gb = st.number_input("Files / object storage (GB)", 0.0, value=float(p["object_storage_gb"]),
                               step=50.0, key=k("sgb"))
        s_class = st.selectbox("Storage class", list(classes), index=list(classes).index(p["object_storage_class"]),
                               format_func=lambda c: classes[c]["label"], key=k("sclass"))

    with st.expander("🛢️ Database"):
        dbs = pricing["database"]["instances"]
        d_type = st.selectbox("DB instance type", list(dbs), index=list(dbs).index(p["db_instance_type"]),
                              format_func=lambda t: f"{t}  ({dbs[t]['memory_gib']} GiB)", key=k("dtype"))
        d_count = st.number_input("Number of DB instances", 0, 100, int(p["db_instance_count"]), key=k("dcount"))
        d_hours = st.slider("Hours each DB runs per month", 0, 744, int(p["db_hours_per_instance"]), key=k("dhours"))
        d_models = [m for m in PRICING_MODELS if dbs[d_type].get(m) is not None]
        d_model = st.radio("DB pricing model", d_models,
                           index=d_models.index(p["db_pricing_model"]) if p["db_pricing_model"] in d_models else 0,
                           format_func=PRICING_MODELS.get, horizontal=True, key=k("dmodel"))
        d_multi = st.checkbox(f"High availability ({pricing['meta']['terms']['ha']})", bool(p["db_multi_az"]),
                              key=k("dmulti"))
        d_storage = st.number_input("DB storage per instance (GB)", 0.0, value=float(p["db_storage_gb"]),
                                    step=10.0, key=k("dstorage"))

    with st.expander("🌐 Networking"):
        egress = st.number_input("Data sent out to the internet (GB/month)", 0.0, value=float(p["egress_gb"]),
                                 step=50.0, key=k("egress"))

    with st.expander("λ Serverless comparison workload"):
        reqs = st.number_input("Requests per month", 0, 10_000_000_000, int(p["monthly_requests"]),
                               step=1_000_000, key=k("reqs"))
        dur = st.number_input("Average duration (ms)", 1.0, 900_000.0, float(p["avg_duration_ms"]), key=k("dur"))
        mem = st.select_slider("Function memory (MB)", [128, 256, 512, 1024, 1536, 2048, 3008, 4096, 10240],
                               value=int(p["lambda_memory_mb"]), key=k("mem"))
        gw = pricing["serverless"]["http_gateway"]
        apigw = st.checkbox(f"Include {gw['service']}", bool(p["include_api_gateway"]), key=k("apigw"),
                            disabled=gw.get("built_in", False),
                            help="Built in at no extra cost on this cloud." if gw.get("built_in") else None)

usage = Usage(
    project_name=project, provider=provider, compute_instance_type=c_type, compute_instance_count=int(c_count),
    compute_hours_per_instance=float(c_hours), compute_pricing_model=c_model, block_storage_gb=ebs,
    object_storage_gb=s_gb, object_storage_class=s_class, db_instance_type=d_type,
    db_instance_count=int(d_count), db_hours_per_instance=float(d_hours), db_pricing_model=d_model,
    db_multi_az=d_multi, db_storage_gb=d_storage, egress_gb=egress, free_tier_plan=plan,
    monthly_budget=budget, credit_balance=credits, monthly_requests=int(reqs), avg_duration_ms=dur,
    lambda_memory_mb=int(mem), include_api_gateway=apigw,
)
settings = ForecastSettings(months=int(fc_months), growth_expected=g_exp / 100, growth_low=g_lo / 100,
                            growth_high=g_hi / 100, volatility=vol / 100, account_status=status,
                            scale_servers=scale, simulations=400, seed=preset_fc.seed)

try:
    a = cached_analysis(json.dumps(usage.to_dict()), json.dumps(settings.to_dict()))
except ValueError as err:
    st.error(f"Please check your inputs: {err}")
    st.stop()
est, s, fc = a.estimate, a.serverless, a.forecast
h = forecast_headline(a)
meta, terms = pricing["meta"], pricing["meta"]["terms"]

# ------------------------------------------------------------------ header
st.title("☁️ Cloud Cost Estimator & Budget Forecaster")
st.caption(f"{meta['provider']} {meta['region']} · list prices as of {meta['pricing_snapshot']} · "
           f"forecast: {h['months']} months, {ACCOUNT_STATUS[status].lower()}")

c1, c2, c3, c4 = st.columns(4)
c1.metric("Cost this month", money(est.total), help="Today's usage, after free-tier deductions")
c2.metric(f"Chance within budget ({h['months']} mo)", pct(h["prob"]),
          help="Share of simulated futures where every month stays within the monthly budget")
c3.metric("Budget first exceeded", f"Month {h['first_over']}" if h["first_over"] else "Not expected",
          help="On the expected (P50) path")
c4.metric(f"Expected {h['months']}-month spend", money(h["total_mean"], False),
          help=f"Likely between {money(h['total_p10'], False)} and {money(h['total_p90'], False)}")

box, icon = STATUS_UI[a.status["level"]]
box(f"**{a.status['label']} this month.** {a.status['message']}", icon=icon)

tabs = st.tabs(["📈 Forecast", "☁️ Compare clouds", "📊 This month", "⚖️ On-Demand vs Committed",
                "λ Serverless vs Servers", "🔔 Alerts & advice", "⬇️ Report"])

# ------------------------------------------------------------------ forecast (core feature)
with tabs[0]:
    f = fc.main
    color = PCOLOR[provider]
    if budget <= 0:
        verdict = "Set a monthly budget in the sidebar to see the chance of staying within it."
    elif h["first_over"]:
        verdict = f"On the expected path, the bill passes your **{money(budget, False)}** budget in **month {h['first_over']}**."
    elif h["first_risk"]:
        verdict = f"The expected bill stays within budget, but from **month {h['first_risk']}** there's at least a 1-in-10 chance of overspending."
    else:
        verdict = f"The bill stays within your {money(budget, False)} budget in at least 9 of 10 simulated futures."
    st.subheader(f"The next {h['months']} months on {meta['provider']}")
    st.markdown(verdict)

    fm = pd.DataFrame(f["months"])
    fm["prob_under_pct"] = fm["prob_under"].fillna(0) * 100
    y_max = max(fm["p90"].max(), budget) * 1.12 or 1
    x_enc = alt.X("month:Q", title="Month", scale=alt.Scale(domain=[1, h["months"]]),
                  axis=alt.Axis(tickMinStep=1, format="d"))
    y_scale = alt.Scale(domain=[0, y_max])
    base = alt.Chart(fm).encode(x=x_enc)
    band = base.mark_area(opacity=0.2, color=color).encode(
        y=alt.Y("p10:Q", title="Monthly cost ($)", scale=y_scale, axis=alt.Axis(format="$,.0f")), y2="p90:Q")
    line = base.mark_line(color=color, strokeWidth=2).encode(y=alt.Y("p50:Q", scale=y_scale))
    hover = alt.selection_point(fields=["month"], nearest=True, on="pointerover", empty=False)
    dots = base.mark_point(size=70, filled=True, color=color).encode(
        y=alt.Y("p50:Q", scale=y_scale), opacity=alt.condition(hover, alt.value(1), alt.value(0)),
        tooltip=[alt.Tooltip("month:Q", title="Month"), alt.Tooltip("p50:Q", title="Expected", format="$,.2f"),
                 alt.Tooltip("p10:Q", title="Low (P10)", format="$,.2f"),
                 alt.Tooltip("p90:Q", title="High (P90)", format="$,.2f"),
                 alt.Tooltip("servers_p50:Q", title="Servers"),
                 alt.Tooltip("prob_under_pct:Q", title="Chance under budget (%)", format=".0f"),
                 alt.Tooltip("plan_label:N", title="Free tier")]).add_params(hover)
    rule = base.mark_rule(color="gray").encode(opacity=alt.condition(hover, alt.value(0.4), alt.value(0)))
    layers = [band, line, rule, dots]
    if budget > 0:
        layers.append(alt.Chart(pd.DataFrame({"b": [budget]})).mark_rule(strokeDash=[6, 4], color="gray", strokeWidth=1.5)
                      .encode(y=alt.Y("b:Q", scale=y_scale)))
    if f["events"]:
        stack: dict[int, int] = {}
        ev_rows = []
        for i, ev in enumerate(f["events"], 1):
            j = stack.get(ev["month"], 0)
            stack[ev["month"]] = j + 1
            ev_rows.append(dict(month=ev["month"], y=fm.loc[ev["month"] - 1, "p50"] + y_max * (0.07 + 0.07 * j),
                                n=str(i), title=ev["title"], detail=ev["detail"]))
        evd = alt.Chart(pd.DataFrame(ev_rows)).encode(x=x_enc, y=alt.Y("y:Q", scale=y_scale),
                                                      tooltip=["month:Q", "title:N", "detail:N"])
        layers += [evd.mark_circle(size=330, color="white", stroke="#555", strokeWidth=1.5, opacity=1),
                   evd.mark_text(fontWeight="bold", fontSize=11, color="#191919").encode(text="n:N")]
    st.altair_chart(alt.layer(*layers).properties(height=380), width="stretch")
    st.caption("Line = expected cost (P50) · shaded = likely range, 8 in 10 futures (P10–P90) · "
               "dashed = budget · numbered circles = decision points below")

    st.markdown("#### Decision timeline")
    if not f["events"]:
        st.info("No decisions needed within the forecast horizon.")
    for i, ev in enumerate(f["events"], 1):
        with st.container(border=True):
            left, right = st.columns([1, 6])
            left.markdown(f"**{i} · Month {ev['month']}**")
            right.markdown(f"**{ev['title']}**  \n{ev['detail']}")

    with st.expander("Month-by-month table"):
        st.dataframe(fm[["month", "plan_label", "p10", "p50", "p90", "servers_p50", "traffic_p50", "prob_under_pct"]]
                     .rename(columns={"month": "Month", "plan_label": "Free tier", "p10": "Low (P10)",
                                      "p50": "Expected (P50)", "p90": "High (P90)", "servers_p50": "Servers",
                                      "traffic_p50": "Traffic vs today", "prob_under_pct": "Chance under budget"}),
                     hide_index=True, width="stretch", column_config={
                         "Low (P10)": st.column_config.NumberColumn(format="dollar"),
                         "Expected (P50)": st.column_config.NumberColumn(format="dollar"),
                         "High (P90)": st.column_config.NumberColumn(format="dollar"),
                         "Traffic vs today": st.column_config.NumberColumn(format="%.2fx"),
                         "Chance under budget": st.column_config.NumberColumn(format="%.0f%%")})
    with st.expander("How the forecast works"):
        st.markdown(
            f"- **{settings.simulations} possible futures** are simulated. In each one, traffic grows at a rate "
            f"picked between {g_lo}% and {g_hi}% a month (most often {g_exp}%), plus random ±{vol}% swings.\n"
            "- Traffic drives file storage, data transfer and serverless requests. Servers are added when traffic "
            "outgrows the fleet; the database stays as configured.\n"
            "- Each month is priced with the same engine as the single-month estimate, including free trials "
            "that end and sign-up credits that run out.\n"
            "- The shaded band holds 8 out of 10 futures. The chance within budget counts futures where *every* "
            "month stays under the budget.")

# ------------------------------------------------------------------ compare clouds
with tabs[1]:
    st.subheader("Which cloud is cheapest for this workload?")
    best = fc.comparison["ranking"][0]
    st.markdown(f"{segments_sentence(h['segments'], h['months'])} Over {h['months']} months, "
                f"**{fc.providers[best]['name']}** is cheapest overall.")
    order = [fc.providers[key]["name"] for key in fc.providers]
    cl = pd.DataFrame([{"Month": m["month"], "Cloud": r["name"], "Expected cost": m["p50"]}
                       for r in fc.providers.values() for m in r["months"]])
    x2 = alt.X("Month:Q", scale=alt.Scale(domain=[1, h["months"]]), axis=alt.Axis(tickMinStep=1, format="d"))
    lines = alt.Chart(cl).mark_line(strokeWidth=2).encode(
        x=x2, y=alt.Y("Expected cost:Q", title="Expected monthly cost ($)", axis=alt.Axis(format="$,.0f")),
        color=alt.Color("Cloud:N", scale=alt.Scale(domain=order, range=[PCOLOR[key] for key in fc.providers]),
                        legend=alt.Legend(orient="top", title=None)),
        strokeDash=alt.StrokeDash("Cloud:N", scale=alt.Scale(domain=order, range=[PDASH[key] for key in fc.providers]),
                                  legend=None))
    hov2 = alt.selection_point(fields=["Month"], nearest=True, on="pointerover", empty=False)
    rule2 = alt.Chart(cl).mark_rule(color="gray").encode(
        x=x2, opacity=alt.condition(hov2, alt.value(0.4), alt.value(0)),
        tooltip=[alt.Tooltip("Month:Q")] + [alt.Tooltip(f"{n}:Q", format="$,.2f") for n in order]
    ).transform_pivot("Cloud", value="Expected cost", groupby=["Month"]).add_params(hov2)
    cl_layers = [lines, rule2]
    if budget > 0:
        cl_layers.append(alt.Chart(pd.DataFrame({"b": [budget]})).mark_rule(strokeDash=[6, 4], color="gray")
                         .encode(y="b:Q"))
    st.altair_chart(alt.layer(*cl_layers).properties(height=360), width="stretch")

    this_month = {c["provider"]: c["monthly"] for c in (a.clouds or [])}
    table = []
    for key in fc.comparison["ranking"]:
        r = fc.providers[key]
        u2 = r["usage"]
        table.append({
            "Cloud": r["name"], "Servers": f"{u2.compute_instance_count} x {u2.compute_instance_type}",
            "Database": u2.db_instance_type,
            "Storage": pricings[key]["object_storage"]["classes"][u2.object_storage_class]["label"],
            "This month": this_month.get(key),
            "Month 1": r["months"][0]["p50"], f"Month {h['months']}": r["months"][-1]["p50"],
            f"{h['months']}-month total": r["totals"]["mean"],
            "Chance within budget": (r["prob_within_budget"] or 0) * 100,
        })
    st.dataframe(pd.DataFrame(table), hide_index=True, width="stretch", column_config={
        "This month": st.column_config.NumberColumn(format="dollar"),
        "Month 1": st.column_config.NumberColumn(format="dollar"),
        f"Month {h['months']}": st.column_config.NumberColumn(format="dollar"),
        f"{h['months']}-month total": st.column_config.NumberColumn(format="dollar"),
        "Chance within budget": st.column_config.NumberColumn(format="%.0f%%")})
    st.caption("Matching rule: the cheapest size with at least the same memory, storage with the same access "
               "pattern, and the same commitment term where offered. Switch **Cloud provider** in the sidebar to "
               "see any cloud in full detail.")
    with st.expander("Free trials and credits used for each cloud"):
        for key, r in fc.providers.items():
            st.markdown(f"**{r['name']}:** {r['account_note']}")
            for n in r.get("mapping_notes", []):
                st.markdown(f"- {n}")

# ------------------------------------------------------------------ this month: breakdown
with tabs[2]:
    cats = pd.DataFrame([{"Category": c, "Monthly cost": v} for c, v in est.by_category().items()])
    cats["Share"] = cats["Monthly cost"] / est.total if est.total else 0
    bar = alt.Chart(cats).mark_bar(color=S1, cornerRadiusEnd=4, size=22).encode(
        x=alt.X("Monthly cost:Q", title="Monthly cost ($)", axis=alt.Axis(format="$,.0f", grid=True)),
        y=alt.Y("Category:N", sort="-x", title=None),
        tooltip=[alt.Tooltip("Category:N"), alt.Tooltip("Monthly cost:Q", format="$,.2f"),
                 alt.Tooltip("Share:Q", format=".0%")])
    labels = bar.mark_text(align="left", dx=6, color="gray").encode(text=alt.Text("Monthly cost:Q", format="$,.2f"))
    st.subheader("Where the money goes this month")
    st.altair_chart((bar + labels).properties(height=200), width="stretch")

    st.subheader("Line-by-line breakdown")
    st.caption("Free-tier allowances are subtracted from usage first; only the billable remainder is priced.")
    df = pd.DataFrame([li.to_dict() for li in est.line_items]).rename(columns={
        "category": "Category", "item": "Item", "quantity": "Usage", "unit": "Unit",
        "free_applied": "Free tier", "billable": "Billable", "rate": "Rate", "cost": "Monthly cost",
        "list_cost": "Without free tier", "formula": "Working"})
    st.dataframe(df, hide_index=True, width="stretch", column_config={
        "Monthly cost": st.column_config.NumberColumn(format="$%.2f"),
        "Without free tier": st.column_config.NumberColumn(format="$%.2f"),
        "Usage": st.column_config.NumberColumn(format="%.0f"),
        "Free tier": st.column_config.NumberColumn(format="%.0f"),
        "Billable": st.column_config.NumberColumn(format="%.0f"),
        "Working": st.column_config.TextColumn(width="large")})

# ------------------------------------------------------------------ on-demand vs committed
with tabs[3]:
    st.subheader(f"What if you commit for 1 or 3 years? ({terms['commitment']})")
    st.caption("Commitments lower the hourly rate, but you pay for every hour whether the server runs or not.")
    tot = pd.DataFrame(a.commitments["totals"])
    cols = st.columns(len(tot))
    for col, (_, t) in zip(cols, tot.iterrows()):
        col.metric(t["label"], money(t["monthly"]) + "/mo",
                   delta=None if t["model"] == "on_demand" else f"{money(t['savings_monthly'])} ({t['savings_pct']:.0%})",
                   help=t["note"] or None)
    chart = alt.Chart(tot).mark_bar(color=S1, cornerRadiusEnd=4, size=40).encode(
        x=alt.X("label:N", sort=list(PRICING_MODELS.values()), title=None, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("annual:Q", title="Annual cost, whole architecture ($)", axis=alt.Axis(format="$,.0f")),
        tooltip=[alt.Tooltip("label:N", title="Model"), alt.Tooltip("monthly:Q", format="$,.2f", title="Monthly"),
                 alt.Tooltip("annual:Q", format="$,.2f", title="Annual"),
                 alt.Tooltip("savings_pct:Q", format=".0%", title="Saving")])
    st.altair_chart((chart + chart.mark_text(dy=-8, color="gray").encode(text=alt.Text("annual:Q", format="$,.0f")))
                    .properties(height=280), width="stretch")
    rows = pd.DataFrame(a.commitments["rows"])
    rows = rows[rows["available"]].copy()
    rows["breakeven_hours"] = ["–" if pd.isna(hh) else f"{hh:,.0f} h ({pc:.0%} of month)"
                               for hh, pc in zip(rows["breakeven_hours"], rows["breakeven_pct"])]
    rows = rows[["resource", "label", "hourly_rate", "monthly", "annual", "savings_monthly", "breakeven_hours"]]
    st.dataframe(rows.rename(columns={"resource": "Resource", "label": "Model", "hourly_rate": "Rate/h",
                                      "monthly": "Monthly", "annual": "Annual", "savings_monthly": "Saving/mo",
                                      "breakeven_hours": "Break-even (h/month)"}),
                 hide_index=True, width="stretch", column_config={
                     "Rate/h": st.column_config.NumberColumn(format="$%.4f"),
                     "Monthly": st.column_config.NumberColumn(format="$%.2f"),
                     "Annual": st.column_config.NumberColumn(format="$%.2f"),
                     "Saving/mo": st.column_config.NumberColumn(
                         format="dollar", help="Negative means the commitment costs more than On-Demand")})
    st.info("**How to read break-even:** if a resource runs more hours per month than its break-even, "
            "the commitment is cheaper. Below it, stay On-Demand.", icon="💡")

# ------------------------------------------------------------------ serverless vs servers
with tabs[4]:
    st.subheader("Serverless vs always-on servers")
    m1, m2, m3 = st.columns(3)
    m1.metric("Serverless at your traffic", money(s["serverless"]["total"]), help=s["label"])
    m2.metric("Servers, On-Demand", money(s["provisioned_on_demand"]))
    m3.metric("Break-even traffic", f"{human(s['breakeven_requests_on_demand'])} req/mo",
              help="Below this many requests a month, serverless is cheaper than On-Demand servers.")
    winner = "Serverless" if s["cheaper"] == "serverless" else "Provisioned servers"
    st.write(f"**{winner}** is cheaper by **{money(s['difference'])}/month** at "
             f"{usage.monthly_requests:,} requests/month ({s['label']}).")
    order3 = ["Serverless", "Servers, On-Demand", "Servers, 1-yr commitment"]
    long = pd.DataFrame([
        {"Requests": pt["requests"], "Option": name, "Monthly cost": pt[key]}
        for pt in s["curve"]
        for name, key in zip(order3, ["serverless", "provisioned_on_demand", "provisioned_reserved_1yr"])])
    y3 = max(s["provisioned_on_demand"], s["provisioned_reserved_1yr"], s["serverless"]["total"]) * 1.8 or 1
    x_enc3 = alt.X("Requests:Q", scale=alt.Scale(type="log"), title="Requests per month (log scale)",
                   axis=alt.Axis(format="~s"))
    base3 = alt.Chart(long).encode(
        x=x_enc3, y=alt.Y("Monthly cost:Q", scale=alt.Scale(domain=[0, y3]), title="Monthly cost ($)",
                          axis=alt.Axis(format="$,.0f")),
        color=alt.Color("Option:N", scale=alt.Scale(domain=order3, range=[S1, S2, S3]),
                        legend=alt.Legend(orient="top", title=None)),
        strokeDash=alt.StrokeDash("Option:N", scale=alt.Scale(domain=order3, range=[[1, 0], [1, 0], [6, 4]]),
                                  legend=None))
    hov3 = alt.selection_point(fields=["Requests"], nearest=True, on="pointerover", empty=False)
    rule3 = alt.Chart(long).mark_rule(color="gray").encode(
        x=x_enc3, opacity=alt.condition(hov3, alt.value(0.5), alt.value(0)),
        tooltip=[alt.Tooltip("Requests:Q", format=",.0f")] + [alt.Tooltip(f"{n}:Q", format="$,.2f") for n in order3]
    ).transform_pivot("Option", value="Monthly cost", groupby=["Requests"]).add_params(hov3)
    you = alt.Chart(pd.DataFrame([{"Requests": max(usage.monthly_requests, 1), "Monthly cost": s["serverless"]["total"],
                                   "label": f"You: {human(usage.monthly_requests)} req"}])).encode(
        x=x_enc3, y=alt.Y("Monthly cost:Q", scale=alt.Scale(domain=[0, y3])))
    layers3 = [base3.mark_line(strokeWidth=2, clip=True), rule3, you.mark_point(size=80, filled=True, color=S1),
               you.mark_text(dx=-10, dy=-10, align="right", color="gray").encode(text="label:N")]
    if s["breakeven_requests_on_demand"]:
        be = pd.DataFrame([{"Requests": s["breakeven_requests_on_demand"]}])
        layers3.append(alt.Chart(be).mark_rule(strokeDash=[3, 3], color="gray").encode(x=x_enc3))
    st.altair_chart(alt.layer(*layers3).properties(height=360), width="stretch")
    with st.expander("Serverless cost working"):
        sv = s["serverless"]
        st.markdown(
            f"- Memory billed: {sv['memory_mb']:,.0f} MB · compute: {sv['gb_seconds']:,.0f} GB-s − free grant = "
            f"{sv['billable_gb_seconds']:,.0f} billable"
            + (f" · CPU: {sv['vcpu_seconds']:,.0f} vCPU-s − free grant = {sv['billable_vcpu_seconds']:,.0f} billable"
               if sv["vcpu_seconds"] else "") + f" → {money(sv['compute_cost'])}\n"
            f"- Requests: {sv['requests']:,.0f} − free grant = {sv['billable_requests']:,.0f} billable → "
            f"{money(sv['request_cost'])}\n- HTTP front door: {money(sv['api_gateway_cost'])}\n"
            f"- **Total: {money(sv['total'])}/month**")

# ------------------------------------------------------------------ alerts & recommendations
with tabs[5]:
    st.subheader(f"Budget alerts to set up in {terms['budgets']}")
    if a.alerts:
        al = pd.DataFrame(a.alerts)
        al["would_trigger"] = al["would_trigger"].map({True: "⚠️ Yes", False: "No"})
        st.dataframe(al.rename(columns={"threshold_pct": "Alert at (%)", "amount": "Amount", "type": "Type",
                                        "would_trigger": "Triggered this month?", "action": "Action"}),
                     hide_index=True, width="stretch",
                     column_config={"Amount": st.column_config.NumberColumn(format="$%.2f")})
        fc_alerts = [ev for ev in fc.main["events"] if ev["kind"] in ("risk", "alert", "over")]
        if fc_alerts:
            st.caption("From the forecast: " + " · ".join(f"month {ev['month']}: {ev['title'].lower()}" for ev in fc_alerts))
    else:
        st.info("Set a monthly budget in the sidebar to get alert thresholds.")
    st.subheader("Recommendations")
    for r in a.recommendations:
        with st.container(border=True):
            left, right = st.columns([5, 1])
            left.markdown(f"**{r['title']}**  \n`{r['priority']} priority`")
            if r["monthly_saving"] is not None:
                right.metric("per month", money(abs(r["monthly_saving"])),
                             delta="saving" if r["monthly_saving"] >= 0 else "extra cost",
                             delta_color="normal" if r["monthly_saving"] >= 0 else "inverse",
                             label_visibility="collapsed")
            st.caption(r["detail"])
    st.subheader("Cost guardrails")
    st.markdown("\n".join(f"- {g}" for g in a.guardrails))

# ------------------------------------------------------------------ report download
with tabs[6]:
    st.subheader("Download the cost estimation report")
    st.caption("The HTML report includes the forecast, decision timeline and cloud comparison, is written for "
               "non-technical readers, and prints cleanly to PDF.")
    slug = "".join(ch if ch.isalnum() else "_" for ch in usage.project_name.lower()).strip("_") or "cost_report"
    html_report = to_html(a)
    d1, d2, d3, d4, d5 = st.columns(5)
    d1.download_button("📄 HTML report", html_report, f"{slug}.html", "text/html", width="stretch")
    d2.download_button("📝 Markdown", to_markdown(a), f"{slug}.md", "text/markdown", width="stretch")
    d3.download_button("📊 Line items CSV", to_csv(a), f"{slug}.csv", "text/csv", width="stretch")
    d4.download_button("📈 Forecast CSV", to_forecast_csv(a), f"{slug}_forecast.csv", "text/csv", width="stretch")
    d5.download_button("🧾 JSON (all data)", to_json(a), f"{slug}.json", "application/json", width="stretch")
    with st.expander("Preview HTML report", expanded=False):
        if hasattr(st, "iframe"):  # Streamlit >= 1.52
            st.iframe(html_report, height=900)
        else:
            components.html(html_report, height=900, scrolling=True)

st.divider()
st.caption("Estimates use published list prices and the assumptions in README.md. "
           "Always confirm against the provider's pricing pages before committing spend.")
