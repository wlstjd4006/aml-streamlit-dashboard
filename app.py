"""이상거래 대시보드: 기간 요약 → 탐지 목록 → 관계망 → STR 초안."""
from collections import Counter
from decimal import Decimal
from pathlib import Path
from html import escape
import json

import altair as alt
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from api import get_alerts, get_graph
from ledger import database_path, overview, period_stats
from reporting import create_report_formats, report_ready, to_pdf


st.set_page_config(page_title="이상거래 탐지 대시보드", layout="wide")
st.markdown("""
<style>
.stApp {background:#f6f7fb; color:#192337}
.block-container {max-width:1440px; padding-top:2.2rem}
/* 기능별 패널은 흰색, 패널 바깥은 기존의 연한 회색 */
.st-key-trend_panel,
.st-key-graph_panel,
.st-key-alert_panel,
.st-key-report_panel {
    background-color: #ffffff;
    border-color: #e2e6ee;
    border-radius: 12px;
}
.kpi {background:#fff; border:1px solid #e2e6ee; border-radius:12px; padding:18px 20px}
.kpi small,.kpi span {color:#526078}
.kpi strong {display:block; font-size:1.9rem; line-height:1.45; color:#172236}
.kpi span {font-size:.78rem}
.st-key-trend_panel { margin-top: 16px; }
.network-stats{display:grid;grid-template-columns:repeat(3,1fr);margin:4px 0 10px}
.network-stats div{padding-left:10px;border-left:1px solid #e7eaf0}.network-stats div:first-child{padding:0;border:0}
.network-stats b,.network-stats small{display:block}.network-stats small{color:#66748a;font-size:11px}
.st-key-alert_panel,.st-key-graph_panel{padding:14px!important}
</style>""", unsafe_allow_html=True)

# 반복 조회는 잠시 캐시한다. API 오류는 0건으로 저장하지 않는다.
load_overview = st.cache_data(ttl=3600)(overview)
load_stats = st.cache_data(ttl=300)(period_stats)
load_alerts = st.cache_data(ttl=300, show_spinner=False)(get_alerts)
load_graph = st.cache_data(ttl=120, show_spinner=False)(get_graph)


def metric(column, title, value, note):
    number = "—" if value is None else f"{value:,}"
    column.markdown(f'<div class="kpi"><small>{title}</small><strong>{number}</strong>'
                    f'<span>{escape(note)}</span></div>', unsafe_allow_html=True)


def trend(start, end, daily, alerts):
    """같은 축에서 작은 경보 건수가 사라지지 않도록 발생일을 점으로 표시한다."""
    counts = Counter(a["timestamp"][:10] for a in alerts)
    days = pd.date_range(start, end)
    df = pd.DataFrame({
        "날짜": days, "거래": [daily.get(d.date().isoformat(), 0) for d in days],
        "탐지": [counts.get(d.date().isoformat(), 0) for d in days],
    })
    tip = [alt.Tooltip("날짜:T", format="%Y-%m-%d"), "거래:Q"]
    if alerts:
        tip.append("탐지:Q")
    base = alt.Chart(df).encode(x=alt.X("날짜:T", title=None, axis=alt.Axis(format="%m/%d")),
                                y=alt.Y("거래:Q", title="거래 건수"), tooltip=tip)
    line = base.mark_line(color="#456bee", point=len(days) == 1)
    dots = base.transform_filter(alt.datum["탐지"] > 0).mark_circle(size=68, color="#de495c")
    st.altair_chart((line + dots).properties(height=220), use_container_width=True)


def account_label(account_id: str) -> str:
    """숫자 계좌 ID는 화면에서 앞 3자리·다음 3자리·나머지로 나누어 읽는다."""
    if account_id.isascii() and account_id.isdigit() and len(account_id) > 6:
        return f"{account_id[:3]}-{account_id[3:6]}-{account_id[6:]}"
    return account_id


# 색은 계좌 자체의 신용도가 아니라, 그래프에 포함된 경보 거래의 점수를 뜻한다.
def risk_style(score):
    if score is None:
        return "점수 미확인", "#64748b", "#eef1f5"
    if score >= 0.90:
        return "고위험", "#cc374c", "#fff0f2"
    return "경보", "#b8660c", "#fff4dd"


def show_network(nodes, edges, alerts, height=245):
    """Graph API의 nodes/edges를 웹브라우저의 Cytoscape.js에 전달합니다."""
    scores = {a["transaction_id"]: a["fraud_score"] for a in alerts}
    account_scores = {}
    for edge in edges:
        score = scores.get(edge["id"])
        if score is not None:
            for account in (edge["source"], edge["target"]):
                account_scores[account] = max(score, account_scores.get(account, 0))

    graph_nodes = []
    for node in nodes:
        account = str(node["id"])
        risk, color, _ = risk_style(account_scores.get(account))
        graph_nodes.append({"data": {"id": account, "label": account_label(account),
                                     "risk": risk, "color": color}})
    elements = (graph_nodes + [
        {"data": {"id": str(e["id"]), "source": str(e["source"]),
                  "target": str(e["target"]), "amount": e.get("amount"),
                  "currency": e.get("currency", "")},
         "classes": "target" if e.get("is_target") else ""}
        for e in edges
    ])
    # JSON을 HTML의 <script>에 넣을 때 태그 종료 구문은 반드시 이스케이프합니다.
    data = json.dumps(elements, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = """<!doctype html><html><head><meta charset="utf-8">
<script src="https://cdnjs.cloudflare.com/ajax/libs/cytoscape/3.30.4/cytoscape.min.js"></script>
<style>body{margin:0;font:12px sans-serif;background:#111827;color:white}
body{position:relative;border-radius:9px;overflow:hidden;background:#101219}
#cy{height:__HEIGHT__px;background-image:linear-gradient(#ffffff09 1px,transparent 1px),linear-gradient(90deg,#ffffff09 1px,transparent 1px);background-size:56px 56px}
#legend,#info{position:absolute;background:#10131dec;color:#e8ecf4;font-size:10px;border-radius:5px;padding:5px 7px;pointer-events:none}
#legend{top:8px;left:8px;line-height:1.7}#info{bottom:7px;left:7px;max-width:85%;overflow-wrap:anywhere}#info:empty{display:none}</style>
</head><body><div id="cy"></div><div id="legend"><b style="color:#ee5265">●</b> 고위험 경보<br><b style="color:#e3942a">●</b> 경보<br><b style="color:#8996ab">●</b> 점수 미확인</div><div id="info"></div>
<script>
const items=__DATA__;
if(typeof cytoscape==='undefined'){
  document.getElementById('info').textContent='그래프 라이브러리를 불러오지 못했습니다.';
}else{
const cy=cytoscape({container:document.getElementById('cy'),elements:items,
 layout:{name:'cose',animate:false,padding:32},
 style:[
  {selector:'node',style:{'label':'','background-color':'data(color)','color':'white',
    'text-valign':'center','text-halign':'center','width':20,'height':20,'border-width':1,'border-color':'#abb5c7'}},
  {selector:'edge',style:{'width':1.4,'line-color':'#586980','target-arrow-color':'#8191a9',
    'target-arrow-shape':'triangle','curve-style':'bezier','opacity':0.85}},
  {selector:'edge.target',style:{'width':3,'line-style':'dashed','line-color':'#ef4444','target-arrow-color':'#ef4444'}}]});
cy.on('tap','edge',ev=>{const d=ev.target.data();
 document.getElementById('info').textContent=d.id+' · '+ev.target.source().data('label')+' → '+ev.target.target().data('label')+
 ' · '+Number(d.amount).toLocaleString('ko-KR')+' '+d.currency;});
cy.on('tap','node',ev=>{document.getElementById('info').textContent='계좌 ID: '+ev.target.data('label')+' · '+ev.target.data('risk');});
}
</script></body></html>""".replace("__DATA__", data)
    components.html(html.replace("__HEIGHT__", str(height)), height=height + 2, scrolling=False)



def report_panel(alert, graph, generate):
    """거래 ID별로 초안과 편집 상태를 분리한다."""
    tx = alert["transaction_id"]
    drafts = st.session_state.setdefault("str_drafts", {})
    originals = st.session_state.setdefault("str_original_html", {})
    key = f"edit_{tx}"
    if not report_ready():
        st.caption("STR 초안 생성에는 서버의 OpenAI API 키가 필요합니다.")
    if generate and graph and report_ready():
        try:
            with st.spinner("거래 근거를 검증하고 초안을 작성하는 중…"):
                draft, html = create_report_formats(alert, graph)
            originals[tx] = html
            drafts[tx] = draft
            st.session_state[key] = draft
        except Exception as exc:
            st.error(f"보고서 생성 실패: {exc}")
    if tx in originals:
        html = originals[tx]
        st.download_button("생성 원본 HTML 다운로드", html.encode("utf-8"),
                           f"STR_{tx}.html", "text/html", key=f"html_{tx}")
        with st.expander("생성 원본 HTML 미리보기", expanded=True):
            components.html(html, height=680, scrolling=True)
    if tx in drafts:
        if key not in st.session_state:
            st.session_state[key] = drafts[tx]
        edited = st.text_area("STR 초안 검토 및 편집", key=key, height=320)
        drafts[tx] = edited
        with st.expander("편집본 미리보기"):
            st.markdown(edited)
        try:
            st.download_button("편집본 PDF 다운로드", to_pdf(edited), f"STR_{tx}.pdf", "application/pdf")
        except Exception as exc:
            st.error(f"PDF 생성 실패: {exc}")


# 얇은 표 안의 체크박스와 보고서 버튼이 같은 거래 ID를 Streamlit에 전달한다.
render_table = components.declare_component(
    "fraud_alert_table", path=str(Path(__file__).parent / "alert_table")
)


def alert_list(alerts, start, end):
    ordered = sorted(alerts, key=lambda a: a["fraud_score"], reverse=True)
    by_id = {a["transaction_id"]: a for a in ordered}
    totals = Counter()
    rows = []
    for a in ordered:
        risk, ink, _ = risk_style(a["fraud_score"])
        stamp = pd.Timestamp(a["timestamp"]).tz_convert("UTC")
        amount = Decimal(str(a["amount"]))
        totals[a["currency"]] += amount
        rows.append(dict(
            id=a["transaction_id"], sender=account_label(str(a["sender_account"])),
            receiver=account_label(str(a["receiver_account"])), score=a["fraud_score"],
            date=stamp.strftime("%m.%d %H:%M"), fullDate=stamp.isoformat(),
            amount=f"{amount:,} {a['currency']}", typology=a.get("predicted_typology") or "미제공",
            risk=risk, ink=ink,
        ))
    # 통화가 다르면 금액을 합산하지 않는다.
    summary = " · ".join(f"{v:,} {k}" for k, v in sorted(totals.items()))
    initial = rows[0]["id"]
    event = render_table(rows=rows, initial=initial, ready=report_ready(),
                         total=summary if len(totals) == 1 else f"{len(totals)}개 통화",
                         totalDetail=summary, types=len({r["typology"] for r in rows} - {"미제공"}),
                         key=f"alerts_{start}_{end}", default=None)
    selected = by_id.get(event["id"] if event else initial)
    generate = False
    if selected and event and event["action"] == "report" and report_ready():
        # 입력 위젯이 다시 그려질 때 같은 보고서를 두 번 생성하지 않는다.
        if event["event"] != st.session_state.get("last_report_event"):
            st.session_state["last_report_event"] = event["event"]
            generate = True
    return selected, generate


def main():
    st.title("이상거래 탐지 현황")
    try:
        first, last, total_accounts = load_overview()
        st.caption(f"거래·계좌: {database_path().name}에 포함된 거래 기준 · 이상 탐지: Results API 기준")
        dates = st.date_input("조회 기간 (UTC)", value=(max(first, last.replace(day=1)), last),
                              min_value=first, max_value=last, format="YYYY-MM-DD")
        if len(dates) != 2:
            st.info("종료일을 선택해 주세요.")
            return
        start, end = dates
        daily, active = load_stats(start, end)
    except (RuntimeError, ValueError) as exc:
        st.error(str(exc))
        return

    alerts = []
    api_error = None
    try:
        with st.spinner("탐지 내역 조회 중…"):
            alerts = sorted(load_alerts(start, end), key=lambda a: a["timestamp"], reverse=True)
    except (RuntimeError, ValueError) as exc:
        api_error = str(exc)
        st.error(api_error)

    cols = st.columns(4)
    metric(cols[0], "총 계좌 수", total_accounts, "연결된 DB 전체 · 고유 계좌")
    metric(cols[1], "활성 계좌 수", active, "선택 기간 · 송금 또는 수취")
    metric(cols[2], "거래 수", sum(daily.values()), "선택 기간 · 원장 거래")
    metric(cols[3], "이상 탐지 건수", None if api_error else len(alerts), "선택 기간 · Results 경보")
    with st.container(border=True, key="trend_panel"):
        st.subheader("거래 수 추이")
        st.caption("파란 선은 일별 거래 수, 붉은 점은 경보 발생일입니다.")
        trend(start, end, daily, alerts)

    alert, generate = None, False
    graph_col, list_col = st.columns([1, 2.45])
    with list_col, st.container(border=True, key="alert_panel"):
        st.markdown("#### 이상거래 탐지 내역")
        if alerts:
            st.caption("위험도순으로 정렬된 거래입니다. 계좌를 선택하면 왼쪽에 관계망이 표시됩니다.")
            alert, generate = alert_list(alerts, start, end)
        else:
            st.info("경보 조회에 실패했습니다." if api_error else "선택 기간에 탐지된 거래가 없습니다.")

    graph = None
    with graph_col, st.container(border=True, key="graph_panel"):
        st.markdown("#### 이상거래 Subgraph")
        st.caption("연결 계좌 간 거래 네트워크를 시각화합니다.")
        if alert:
            try:
                with st.spinner("관계망을 불러오는 중…"):
                    graph = load_graph(alert["transaction_id"])
                data = graph["graph"]
                show_network(data["nodes"], data["edges"], alerts)
                stats = [(len(data["nodes"]), "연결 계좌 수"),
                         (len(data["edges"]), "송금 거래 수"),
                         (len(graph["missing_transaction_ids"]), "누락 거래 수")]
                st.markdown('<div class="network-stats">' + "".join(
                    f"<div><b>{n:,}</b><small>{label}</small></div>" for n, label in stats
                ) + "</div>", unsafe_allow_html=True)
                with st.expander("전체 그래프 보기"):
                    show_network(data["nodes"], data["edges"], alerts, height=460)
            except (ValueError, RuntimeError) as exc:
                st.warning(str(exc))
                st.button("관계망 다시 조회", key="retry_graph")
        else:
            st.caption("탐지 내역에서 거래를 체크하면 계좌 관계망이 표시됩니다.")

    if alert and (generate or alert["transaction_id"] in st.session_state.get("str_drafts", {})):
        with list_col, st.container(border=True, key="report_panel"):
            report_panel(alert, graph, generate)


main()
