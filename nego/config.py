"""설정 로딩. config/*.json 만 고치면 코드 수정 없이 동작이 바뀐다."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .http_client import ApiConfig
from .screen import ScreenConfig

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


class ConfigError(Exception):
    pass


def _read_json(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"설정 파일이 없습니다: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise ConfigError(f"설정 파일 JSON 오류 ({path.name}): {err}") from err


@dataclass
class AppConfig:
    screen: ScreenConfig
    held_names: list[str]
    held_raw: dict
    api: ApiConfig
    lookback_days: int
    output_dir: Path
    # 코드 → 이름 사전 (codes.json + code_names.json). 첨부파일이 코드만 적은
    # 미보유 자격에 이름을 붙이는 데 쓴다.
    code_names: dict[str, str] | None = None


DEFAULT_COMPANY = "jiil"


def list_companies(config_dir: Path | None = None) -> list[dict]:
    """웹앱 회사 고르기 목록(config/companies.json, 2026-11-24) — 파일이 없으면 지일 하나."""
    path = (config_dir or DEFAULT_CONFIG_DIR) / "companies.json"
    rows = _read_json(path).get("companies", []) if path.exists() else []
    rows = [r for r in rows if isinstance(r, dict) and str(r.get("id") or "").strip()]
    return rows or [{"id": DEFAULT_COMPANY, "name": "지일", "fullName": "(주)지일", "held": "held_qualifications.json"}]


def held_file(company: str | None, config_dir: Path | None = None) -> Path:
    directory = config_dir or DEFAULT_CONFIG_DIR
    for row in list_companies(directory):
        if row["id"] == (company or DEFAULT_COMPANY):
            return directory / str(row.get("held") or "held_qualifications.json")
    raise ConfigError(f"모르는 회사: {company}")


def report_company() -> str | None:
    """정기 보고(CLI)를 어느 회사로 돌리는지 — `python -m nego --company grida`가 환경변수 NEGO_COMPANY에 둔다.
    지일(기본)이면 None. 보고 제목·보고 기록 파일·피드백 시트 탭·메일 받는 사람이 이 값으로 갈린다(2026-11-24 그리다)."""
    value = os.environ.get("NEGO_COMPANY", "").strip()
    return value if value and value != DEFAULT_COMPANY else None


def company_name(company: str | None) -> str:
    for row in list_companies():
        if row["id"] == (company or DEFAULT_COMPANY):
            return str(row.get("name") or row["id"])
    return str(company or "")


def company_tag(company: str | None = None) -> str:
    """보고 제목 앞 '[지일] '·'[그리다] '(2026-11-24 사용자 — 지일 보고에도 회사 이름)."""
    company = company if company is not None else report_company()
    return f"[{company_name(company or DEFAULT_COMPANY)}] "


def load_config(config_dir: Path | None = None, company: str | None = None) -> AppConfig:
    """`company`(companies.json의 id)를 주면 그 회사의 보유 자격 파일을 쓴다 — 키워드·수집 규칙은 같다."""
    directory = config_dir or DEFAULT_CONFIG_DIR

    keywords = _read_json(directory / "keywords.json")
    codes = _read_json(directory / "codes.json")
    held = _read_json(held_file(company, directory) if company else directory / "held_qualifications.json")
    if config_dir is None:  # 그 회사 서류 폴더의 경쟁입찰참가자격등록증 PDF로 더함(지일 제외 — nego/regcert.py)
        from .regcert import apply as _apply_cert

        held = _apply_cert(held, company)
    # 선택 파일 — 없어도 동작한다.
    code_names_path = directory / "code_names.json"
    code_names_raw = _read_json(code_names_path) if code_names_path.exists() else {}

    from .qualify import load_code_names, load_held_names

    service_key = os.environ.get("NARA_SERVICE_KEY", "").strip()

    screen = ScreenConfig(
        keywords=list(keywords.get("keywords", [])),
        exclude_keywords=list(keywords.get("excludeKeywords", [])),
        hard_exclude_keywords=list(keywords.get("hardExcludeKeywords", [])),
        exclude_exceptions=dict(keywords.get("excludeKeywordExceptions", {})),
        keyword_skip_when=dict(keywords.get("keywordSkipWhen", {})),
        keyword_work_types={k: list(v) for k, v in dict(keywords.get("keywordWorkTypes", {})).items()},
        loose_keywords={k: list(v) for k, v in dict(keywords.get("looseKeywords", {})).items()},
        loose_fillers=list(keywords.get("looseKeywordFillers", [])),
        license_work_types=list(keywords.get("licenseRouteWorkTypes", [])),
        license_keep_words=list(keywords.get("licenseRouteKeepWords", [])),
        task_scope_words=list(keywords.get("taskScopeWords", [])),
        # 물품 공고 수집 세부품명 = 등록증 유효 품목(held_qualifications.json) — 2026-10-19 통합 결정 9번
        product_codes=[{"code": str(e.get("code", "")).strip(), "name": e.get("name", "")}
                       for e in held.get("heldProducts", []) if str(e.get("code", "")).strip()],
        industry_codes=list(codes.get("industryCodes", [])),
        local_place=str(held.get("localRoutePlace", "정선") or ""),
    )

    # API_RETRY_DELAYS="10,10,30,70"이면 그 간격으로 그 횟수만큼 재시도(API_MAX_RETRIES보다 우선)
    retry_delays = tuple(float(x) for x in os.environ.get("API_RETRY_DELAYS", "").split(",") if x.strip())
    api = ApiConfig(
        service_key=service_key,
        timeout_sec=float(os.environ.get("API_TIMEOUT_SEC", "30")),
        max_retries=len(retry_delays) if retry_delays else int(os.environ.get("API_MAX_RETRIES", "4")),
        retry_delay_sec=float(os.environ.get("API_RETRY_DELAY_SEC", "1")),
        retry_delays=retry_delays,
        num_of_rows=int(os.environ.get("API_NUM_OF_ROWS", "999")),
        max_pages=int(os.environ.get("API_MAX_PAGES", "100")),
        request_interval_sec=float(os.environ.get("API_REQUEST_INTERVAL_SEC", "0")),
    )

    return AppConfig(
        screen=screen,
        held_names=load_held_names(held),
        held_raw=held,
        api=api,
        lookback_days=int(os.environ.get("LOOKBACK_DAYS", "1")),
        output_dir=Path(os.environ.get("OUTPUT_DIR", "output")),
        # 이름 사전엔 등록 품목(세부품명)도 넣는다 — codes.json엔 이제 업종만 있다
        code_names=load_code_names({**codes, "productCodes": held.get("heldProducts", [])}, code_names_raw),
    )


def redact(text: str, secrets: list[str]) -> str:
    """로그·오류 메시지에서 서비스키를 가린다."""
    out = text
    for secret in secrets:
        if secret and len(secret) > 8:
            out = out.replace(secret, f"{secret[:4]}***{secret[-4:]}")
    return out
