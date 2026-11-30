"""Results API는 경보를, Explanation API는 관계망의 거래 ID를 제공합니다."""
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dt_time, timedelta, timezone
from urllib.parse import quote

import requests

from ledger import transaction_details
from subgraph import build_subgraph

RESULTS_URL = os.getenv(
    "FRAUDGT_RESULTS_URL", "https://fraudgt-results-api.onrender.com"
).rstrip("/")
EXPLANATION_URL = os.getenv(
    "FRAUDGT_EXPLANATION_URL", "https://fraudgt-explanation-api.onrender.com"
).rstrip("/")

# 동일한 모델을 사용하는 두 API의 버전 이름 매핑
MODEL_VERSION_MAP = {
    "fraudgt-two-head-fbeb06e2-825a38b0d255": "fraudgt-two-head-v1"
}

def _id(transaction_id: str) -> str:
    if not isinstance(transaction_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", transaction_id):
        raise ValueError("올바르지 않은 거래 ID입니다.")
    return quote(transaction_id, safe="")


def _request(method: str, base_url: str, path: str, *, params=None, body=None, allow_404=False):
    try:
        response = requests.request(
            method, base_url + path, params=params, json=body,
            timeout=(10, 75), headers={"Accept": "application/json"},
        )
        if allow_404 and response.status_code == 404:
            return None
        response.raise_for_status()
        result = response.json()
    except requests.RequestException as exc:
        raise RuntimeError(f"{method} {path} 호출 실패: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError(f"{path}에서 올바른 JSON을 받지 못했습니다.") from exc
    if not isinstance(result, dict):
        raise RuntimeError(f"{path}의 JSON 형식이 올바르지 않습니다.")
    return result


def _utc_midnight(day: date) -> str:
    return datetime.combine(day, dt_time.min, tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def get_alerts(start_day: date, end_day: date) -> list[dict]:
    """모든 후보를 페이지별로 조회하고 모델이 판정한 경보만 반환한다."""
    if start_day > end_day:
        raise ValueError("시작일은 종료일보다 늦을 수 없습니다.")

    params = {
        "start": _utc_midnight(start_day),
        "end": _utc_midnight(end_day + timedelta(days=1)),
        "page_size": 100,
        # min_score 생략: 응답의 is_alert 플래그 기준으로 정확히 구분
    }
    def read_page(page):
        data = _request("GET", RESULTS_URL, "/api/alerts", params={**params, "page": page})
        if not isinstance(data.get("alerts"), list):
            raise RuntimeError("Results API의 alerts가 배열이 아닙니다.")
        return data

    first = read_page(1)
    items = list(first["alerts"])
    total = first.get("total")
    if not isinstance(total, int) or total < 0:
        raise RuntimeError("Results API에서 전체 후보 수를 확인할 수 없습니다.")
    pages = (total + params["page_size"] - 1) // params["page_size"]
    if pages > 100:
        raise RuntimeError("거래 목록이 10,000건을 초과합니다. 조회 기간을 줄여 주세요.")
    if pages > 1:
        # 첫 페이지로 필요한 요청 수를 확인한 뒤 최대 4개씩 병렬 조회한다.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for data in pool.map(read_page, range(2, pages + 1)):
                if data.get("total") != total:
                    raise RuntimeError("조회 중 거래 목록이 변경됐습니다. 다시 조회해 주세요.")
                items.extend(data["alerts"])
    if len(items) != total or len({x["transaction_id"] for x in items}) != total:
        raise RuntimeError("거래 목록이 완전하지 않습니다. 다시 조회해 주세요.")
    return [item for item in items if item.get("is_alert") is True]


def get_transaction(transaction_id: str) -> dict | None:
    """저장된 유형 후보의 상세 조회. 404면 None, 오류는 예외 발생."""
    return _request("GET", RESULTS_URL, f"/api/alerts/{_id(transaction_id)}", allow_404=True)


def get_explanation(transaction_id: str, model_version: str) -> dict:
    """XAI의 not_requested / pending / completed / failed 확인."""
    return _request(
        "GET", EXPLANATION_URL, f"/api/alerts/{_id(transaction_id)}/explanation",
        params={"model_version": model_version},
    )


def request_explanation(transaction_id: str, model_version: str) -> dict:
    """아직 설명 결과가 없는 경우에만 작업 요청."""
    return _request(
        "POST", EXPLANATION_URL, f"/api/alerts/{_id(transaction_id)}/explanation",
        body={"model_version": model_version},
    )


def _wait_for_explanation(transaction_id: str, model_version: str) -> dict:
    """기존 UI에 새 버튼을 추가하지 않기 위해 내부에서 요청/조회 처리."""
    result = get_explanation(transaction_id, model_version)
    if result.get("status") == "not_requested":
        request_explanation(transaction_id, model_version)
        result = get_explanation(transaction_id, model_version)

    for wait_seconds in (1, 2, 3):
        if result.get("status") != "pending":
            break
        time.sleep(wait_seconds)
        result = get_explanation(transaction_id, model_version)

    status = result.get("status")
    if status == "pending":
        raise RuntimeError("XAI 설명 작업 진행 중입니다. 잠시 뒤 다른 거래를 선택했다가 다시 선택해 주세요.")
    if status == "failed":
        raise RuntimeError("XAI 설명 작업이 실패했습니다. API 서버 상태를 확인해 주세요.")
    if status != "completed":
        raise RuntimeError(f"알 수 없는 XAI 상태: {status!r}")
    return result


def get_graph(transaction_id: str, target: dict | None = None) -> dict:
    """설명 스냅샷의 거래 ID에 원장의 송금 상세를 연결한다."""
    if target is None:
        target = get_transaction(transaction_id)
    elif target.get("transaction_id") != transaction_id:
        raise ValueError("선택 거래 ID가 일치하지 않습니다.")
    if target is None:
        raise RuntimeError("Results API에서 선택 거래의 상세 정보를 조회할 수 없습니다.")
    if target.get("is_alert") is not True:
        raise RuntimeError("XAI는 is_alert=True인 거래에 대해서만 실행합니다.")

    results_version = target.get("model_version")

    if not isinstance(results_version, str) or not results_version:
        raise RuntimeError("Results API에서 모델 버전을 받지 못했습니다.")

    # Results 버전 → Explanation 버전 변환
    explanation_version = MODEL_VERSION_MAP.get(results_version)

    if explanation_version is None:
        raise RuntimeError(
            f"Explanation API에 매핑되지 않은 모델 버전입니다: {results_version}"
        )

    explanation = _wait_for_explanation(transaction_id, explanation_version)

    snapshot = explanation.get("graph_snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("edge_transaction_ids"), list):
        raise RuntimeError("Explanation의 graph_snapshot.edge_transaction_ids를 찾을 수 없습니다.")

    snapshot_ids = [str(value) for value in snapshot["edge_transaction_ids"]]
    by_id = transaction_details(snapshot_ids)
    by_id[transaction_id] = target  # 보고서의 대상 거래는 Results 응답과 일치시킨다.

    graph = build_subgraph(explanation, by_id, transaction_id)
    if not graph["graph"]["edges"]:
        raise RuntimeError("관계도를 그릴 거래 상세 정보를 확보하지 못했습니다.")
    graph["explanation"] = explanation
    return graph
