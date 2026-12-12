"""Editorial chart styles shared by the dashboard."""
import altair as alt
import pandas as pd

LABEL_FONT = "Segoe UI, system-ui, sans-serif"
VALUE_FONT = "Cascadia Mono, Consolas, monospace"


def finish(chart, colors, height=300):
    return (chart.properties(height=height, background=colors["paper"])
        .configure_view(stroke=None)
        .configure_axis(labelFont=VALUE_FONT, titleFont=LABEL_FONT, labelFontSize=12,
                        titleFontSize=12, labelColor=colors["muted"], titleColor=colors["muted"],
                        gridColor=colors["rule"], domain=False, tickColor=colors["rule"],
                        titlePadding=12, labelPadding=7)
        .configure_legend(labelFont=LABEL_FONT, labelColor=colors["muted"], title=None))


def target_chart(details, current=None, hurdle=0.0, *, colors):
    data = details.dropna(subset=["implied_upside"]).sort_values(["implied_upside", "firm"]).copy()
    data["upside"] = data.implied_upside
    q1, median, q3 = data.upside.quantile([.25, .5, .75])
    stats = pd.DataFrame([dict(q1=q1, q3=q3, median=median, zero=0, hurdle=hurdle)])
    base = alt.Chart(stats)
    scale = alt.Scale(zero=True, padding=12)
    axis = alt.Axis(format="+.0%", tickCount=5, labelOverlap=True)
    band = base.mark_rect(color=colors["active"]).encode(
        x=alt.X("q1:Q", title=None, axis=axis, scale=scale), x2="q3:Q")
    zero = base.mark_rule(color=colors["control"]).encode(x="zero:Q")
    mid = base.mark_rule(color=colors["ink"], strokeWidth=2).encode(x="median:Q")
    firms = alt.Chart(data).encode(
        x=alt.X("upside:Q", title=None, axis=axis, scale=scale),
        y=alt.Y("firm:N", sort=data.firm.tolist()[::-1], title=None,
                axis=alt.Axis(labelLimit=110, labelFont=LABEL_FONT, labelColor=colors["ink"], ticks=False, grid=False)),
        color=alt.condition("datum.upside < 0", alt.value(colors["error"]), alt.value(colors["accent"])),
        tooltip=[alt.Tooltip("firm:N", title="Firm"), alt.Tooltip("source_ticker:N", title="Share class"),
            alt.Tooltip("comparable_target:Q", title="Target", format="$,.2f"),
            alt.Tooltip("current_price:Q", title="Price", format="$,.2f"),
            alt.Tooltip("upside:Q", title="Upside", format="+.1%"),
            alt.Tooltip("grade_at:T", title="Opinion", format="%d %b %Y")])
    bars = firms.mark_bar(size=3, opacity=.8)
    dots = firms.mark_circle(size=84, opacity=1, stroke=colors["paper"], strokeWidth=1.5)
    chart = band + zero + bars + mid
    if hurdle:
        chart += base.mark_rule(color=colors["muted"], strokeDash=[4,4]).encode(x="hurdle:Q")
    return finish(chart + dots, colors, height=max(180, min(40 * len(data), 360), 22 * len(data)))


def opportunity_chart(ranking, hurdle=0.0, *, colors):
    data = ranking.dropna(subset=["target_above_price_pct"]).copy()
    data["agreement"] = data.upside_share * 100
    base = alt.Chart(data).encode(
        x=alt.X("agreement:Q", title=f"Valid firms above +{hurdle*100:g}% (%)", scale=alt.Scale(domain=[0,100])),
        y=alt.Y("target_above_price_pct:Q", title="Median target upside (%)"),
        tooltip=[alt.Tooltip("ticker:N", title="Stock"),
                 alt.Tooltip("agreement:Q", title=f"Valid firms above +{hurdle*100:g}% (%)", format=".0f"),
                 alt.Tooltip("target_above_price_pct:Q", title="Median upside (%)", format="+.1f"),
                 alt.Tooltip("target_firms:Q", title="Comparable targets")])
    dots = base.mark_circle(opacity=0.8, stroke=colors["paper"], strokeWidth=1).encode(
        size=alt.Size("target_firms:Q", scale=alt.Scale(range=[60,450]), legend=None),
        color=alt.condition("datum.qualifies", alt.value(colors["accent"]), alt.value(colors["muted"])))
    zero = alt.Chart(pd.DataFrame({"zero":[0]})).mark_rule(color=colors["control"]).encode(y="zero:Q")
    majority = alt.Chart(pd.DataFrame({"majority":[50]})).mark_rule(color=colors["muted"], strokeDash=[4,4]).encode(x="majority:Q")
    layers = zero + majority + dots
    if len(data) <= 15:
        layers += base.mark_text(dy=-13, font=LABEL_FONT, fontSize=12, color=colors["ink"]).encode(text="ticker:N")
    return finish(layers, colors, height=330)
