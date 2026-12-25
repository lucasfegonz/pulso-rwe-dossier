#!/usr/bin/env python3
"""
GitHub Actions Automation for Pharma OS / Pulso RWE:
1) sync-portfolio: Reads Notion DB 2 (PDF Generado / Programado / Publicado),
   updates pulso_rwe_deliverables.json and index.html, and enforces security
   guardrails (zero Canva URLs, zero private Drive folder links).
2) weekly-summary: Summarizes the 3 axes (DB1), Editorial + Topic Bank (DB2 + Banco),
   and CRM Pipeline (DB3) and updates a single in-place callout in Notion Root.

Uses Python 3 stdlib only. Requires NOTION_TOKEN env var.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

ROOT_PAGE_ID = "4360d93a-d28f-810c-9c5f-ff95f74b492b"
TAREAS_DB_ID = "4360d93a-d28f-8179-9eff-f760e8488501"
EDITORIAL_DB_ID = "4360d93a-d28f-81fb-a977-fb866f8236f6"
CRM_DB_ID = "4360d93a-d28f-8115-ab66-e1079062784a"
BANCO_TEMAS_DB_ID = "4370d93a-d28f-811b-ae93-c9337ed172ad"

DEMO_BLINDADA_DRIVE_ID = "1uwazuWMtYUyJ8nX4S1sKUIa4L4Cp8hxU"
INSTAGRAM_PROFILE_URL = "https://www.instagram.com/dr.lucasgonzalezg/"
SUMMARY_PREFIX = "Resumen Semanal Automático — Pharma OS"


def notion_request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    tok = os.environ.get("NOTION_TOKEN", "").strip().strip('"').strip("'")
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    if not tok:
        raise RuntimeError("Missing NOTION_TOKEN environment variable.")
    headers = {
        "Authorization": f"Bearer {tok}",
        "Notion-Version": "2022-06-28",
        "Content-Type": "application/json",
    }
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request("https://api.notion.com/v1" + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Notion {method} {path} HTTP {exc.code}: {body}") from exc


def query_all_db(db_id: str, filter_obj: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        body: dict[str, Any] = {"page_size": 100}
        if filter_obj:
            body["filter"] = filter_obj
        if cursor:
            body["start_cursor"] = cursor
        res = notion_request("POST", f"/databases/{db_id}/query", body)
        rows.extend(res.get("results", []))
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    return rows


def get_all_block_children(block_id: str) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        qs = "?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
        data = notion_request("GET", f"/blocks/{block_id}/children{qs}")
        results.extend(data.get("results", []))
        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor")
    return results


def sanitize_single_line(text: str) -> str:
    cleaned = text.replace("\\n", " ").replace("\r", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def extract_plain_text(rich_list: list[dict[str, Any]]) -> str:
    return "".join(item.get("plain_text", "") for item in rich_list)


def get_page_prop_text(prop: dict[str, Any]) -> str:
    ptype = prop.get("type")
    if ptype == "title":
        return extract_plain_text(prop.get("title", []))
    if ptype == "rich_text":
        return extract_plain_text(prop.get("rich_text", []))
    if ptype == "url":
        return prop.get("url") or ""
    if ptype == "select":
        sel = prop.get("select")
        return sel.get("name", "") if sel else ""
    return ""


def parse_kv_lines(raw_text: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("---"):
            continue
        m = re.match(r"^([A-Z0-9_]+)\s*:\s*(.*)$", line)
        if m:
            current_key = m.group(1)
            parsed[current_key] = m.group(2).strip()
        elif current_key is not None:
            parsed[current_key] = (parsed[current_key] + " " + line).strip()
    return parsed


def parse_pct(raw_val: Any) -> float | None:
    if raw_val is None:
        return None
    s = str(raw_val).strip().replace(",", ".").rstrip("%")
    if not s or s.upper() in {"NONE", "NULL", "N/A", "NA", "-"}:
        return None
    val = float(s)
    if val < 0 or val > 100:
        return None
    return val


def _curated_seeds() -> dict[str, dict[str, Any]]:
    return {
        "PMID:43173026": {
            "id": "PMID:43173026",
            "category": "evidencia",
            "code": "PMID:43173026",
            "date": "2026-12-14",
            "badge_es": "Heart · Dic 2026 · Dual LinkedIn (EN) + Instagram (ES)",
            "badge_en": "Heart · Dec 2026 · Dual LinkedIn (EN) + Instagram (ES)",
            "title_es": "Estatinas (LLT) y Antihipertensivos (AHT): Discontinuación al Año en Atención Primaria",
            "title_en": "Statins (LLT) & Antihypertensives (AHT): 1-Year Primary Care Discontinuation",
            "summary_es": "Revisión sistemática sobre 6.533 registros tamizados y 45 estudios observacionales (29 en terapia hipolipemiante y 16 en antihipertensivos) midiendo brechas de prescripción o dispensación al primer año.",
            "summary_en": "Systematic review screening 6,533 records to synthesize 45 observational primary care studies (29 LLT, 16 AHT) assessing 1-year prescribing and dispensing discontinuation gaps.",
            "bias_es": "Heterogeneidad relevante por indicación clínica (prevención primaria vs. secundaria), tiempo de seguimiento, definición operativa de períodos de gracia (60 vs. 90 días) y reporte inconsistente por edad.",
            "bias_en": "Substantial heterogeneity across clinical indication (primary vs. secondary prevention), follow-up length, grace-period definitions (60 vs. 90 days), and inconsistent age stratification.",
            "bars": [
                {"label_es": "Hipolipemiantes (LLT · 29 estudios)", "label_en": "Lipid-Lowering Therapy (LLT · 29 studies)", "pct": 35.5},
                {"label_es": "Antihipertensivos (AHT · 16 estudios)", "label_en": "Antihypertensives (AHT · 16 studies)", "pct": 47.0},
            ],
            "citation": "Parker SR et al. Heart. 2026 Dec 11. doi:10.1136/heartjnl-2026-328743. PMID: 43173026.",
        },
        "NCT00344513": {
            "id": "NCT00344513",
            "category": "evidencia",
            "code": "NCT00344513",
            "date": "2026-12-05",
            "badge_es": "Registro Clínico · LinkedIn PDF (EN)",
            "badge_en": "Clinical Registry · LinkedIn PDF (EN)",
            "title_es": "OPTIMIZE-HF: Iniciación Intrahospitalaria de Terapia Dirigida por Guías (GDMT)",
            "title_en": "OPTIMIZE-HF: Inpatient Initiation of Guideline-Directed Medical Therapy (GDMT)",
            "summary_es": "Evaluación del registro multicéntrico hospitalario y programa de mejora de calidad al alta en insuficiencia cardíaca para reducir la inercia terapéutica entre hospitalización y consulta ambulatoria.",
            "summary_en": "Assessment of multicenter hospital registry workflows and discharge quality-improvement protocols in heart failure to mitigate post-discharge clinical inertia.",
            "bias_es": "Participación voluntaria no aleatorizada de instituciones participantes y confusión residual no medida frente a ensayos clínicos aleatorizados fase III.",
            "bias_en": "Non-randomized site participation and unmeasured confounding limiting direct causal inference compared with phase III randomized trials.",
            "bars": [],
            "citation": "OPTIMIZE-HF Program. ClinicalTrials.gov Identifier: NCT00344513.",
        },
    }


def _static_tail_entries() -> list[dict[str, Any]]:
    return [
        {
            "id": "PMID:43126253",
            "category": "evidencia",
            "code": "PMID:43126253",
            "date": "2026-12-04",
            "badge_es": "Diabetes Res Clin Pract · Serie Instagram (ES)",
            "badge_en": "Diabetes Res Clin Pract · Instagram Series (ES)",
            "title_es": "Tirzepatide vs. arGLP-1 en DM2 y ERC: Emulación de Ensayo Objetivo en TriNetX (n=19.694)",
            "title_en": "Tirzepatide vs. GLP-1 RA in T2D & CKD: Target Trial Emulation in TriNetX (n=19,694)",
            "summary_es": "Cohorte global TriNetX (2021–2024) con emparejamiento 1:1 por puntaje de propensión (9.847 pacientes/brazo): MAKE HR 0,76 (IC 95%: 0,69–0,83), eventos renales HR 0,86 (0,76–0,97) y mortalidad total HR 0,69 (0,62–0,77).",
            "summary_en": "Global TriNetX network (2021–2024) with 1:1 propensity score matching (9,847 per arm): MAKE HR 0.76 (95% CI: 0.69–0.83), renal events HR 0.86 (0.76–0.97), all-cause mortality HR 0.69 (0.62–0.77).",
            "bias_es": "Aun con comparador activo y emparejamiento 1:1, en redes EHR persiste confusión residual no medida (acceso económico, titulación de dosis y adherencia real), por lo que los hallazgos son asociativos.",
            "bias_en": "Despite active comparator design and 1:1 propensity matching, unmeasured confounding persists in EHR networks (drug access, dose titration, real adherence), making findings associative.",
            "bars": [],
            "citation": "Huang TS, Chang HH et al. Diabetes Res Clin Pract. 2026 Dec 2:113699. PMID: 43126253.",
            "links": [
                {"label_es": "Ver publicación en Instagram (@dr.lucasgonzalezg)", "label_en": "View post on Instagram (@dr.lucasgonzalezg)", "url": INSTAGRAM_PROFILE_URL, "primary": True}
            ],
        },
        {
            "id": "ICH-M14",
            "category": "evidencia",
            "code": "ICH M14",
            "date": "2026-12-03",
            "badge_es": "Estándar Regulatorio RWD · Serie Instagram (ES)",
            "badge_en": "Regulatory RWD Standard · Instagram Series (ES)",
            "title_es": "ICH M14 (Step 4 Sep 2025 / EMA Step 5 Mar 2026): Seguridad Farmacoepidemiológica con RWD",
            "title_en": "ICH M14 (Step 4 Sep 2025 / EMA Step 5 Mar 2026): Pharmacoepidemiologic Safety with RWD",
            "summary_es": "Síntesis técnica de los requisitos armonizados FDA/EMA/PMDA para estudios no intervencionales de seguridad: evaluación iterativa de factibilidad, data fitness-for-use y transportabilidad regulatoria.",
            "summary_en": "Technical synthesis of harmonized FDA/EMA/PMDA non-interventional safety study expectations: iterative feasibility evaluation, data fitness-for-use, and regulatory transportability.",
            "bias_es": "Ningún ajuste estadístico posterior corrige una exposición mal documentada o desenlaces mal codificados en la historia clínica origen; exige pre-especificación previa al análisis y plan explícito de datos faltantes.",
            "bias_en": "Post-hoc statistical adjustment cannot rescue poorly captured exposure or outcome coding in source EHR; demands upfront protocol pre-specification and missing-data sensitivity plans.",
            "bars": [],
            "citation": "ICH M14 Guideline (Step 4, 04 Sep 2025); EMA/CHMP/ICH/155061/2024 (Step 5, effective 18 Mar 2026).",
            "links": [
                {"label_es": "Ver síntesis en Instagram (@dr.lucasgonzalezg)", "label_en": "View series on Instagram (@dr.lucasgonzalezg)", "url": INSTAGRAM_PROFILE_URL, "primary": True}
            ],
        },
        {
            "id": "BLINDADA-V2",
            "category": "ingenieria",
            "code": "DEMO-SINT v2.0",
            "date": "2026-12-14",
            "badge_es": "Arquitectura Clínica · Demo con Caso Sintético",
            "badge_en": "Clinical Architecture · Synthetic Case Demo",
            "title_es": "Historia Clínica Blindada v2.0 — Demo Offline con Caso Sintético",
            "title_en": "Shielded Clinical Record v2.0 — Standalone Offline Synthetic Demo",
            "summary_es": "Prototipo funcional en tres capas desacopladas de laboratorio local: normaliza analitos, verifica 6 exámenes mínimos ambulatorios, calcula deltas longitudinales, estadifica CKM 2026 / KDIGO / CKD-EPI (2009 y 2021) e incluye un filtro demostrativo que bloquea campos identificables en exportación local (alineado con principios internacionales de minimización de datos).",
            "summary_en": "Self-contained LIS-agnostic 3-layer prototype: harmonizes lab analytes, audits minimum chronic panel coverage, computes longitudinal deltas, runs CKM 2026 / KDIGO / CKD-EPI (2009 & 2021), and includes a local identifier-blocking filter on synthetic data (aligned with international pharma data-minimization standards).",
            "bias_es": "Archivo descargable autocontenido precargado con un caso ficticio sintético; sin credenciales institucionales, sin servidores locales y sin afirmación de certificación legal verificada.",
            "bias_en": "Standalone downloadable HTML file pre-loaded with a synthetic fictitious case; no institutional credentials, no local server setup, and no claim of verified legal certification.",
            "bars": [],
            "layerInspector": True,
            "citation": "Contrato Canónico v1.0.0 · CKM 2026 / KDIGO / CKD-EPI 2009 & 2021 · Demo con caso sintético.",
            "citation_en": "Canonical Contract v1.0.0 · CKM 2026 / KDIGO / CKD-EPI 2009 & 2021 · Synthetic case demo.",
            "links": [
                {"label_es": "Descargar Demo Offline (.html)", "label_en": "Download Offline Demo (.html)", "url": f"https://drive.google.com/uc?export=download&id={DEMO_BLINDADA_DRIVE_ID}", "primary": True}
            ],
        },
        {
            "id": "SIM-LATAM-CV",
            "category": "metodologia",
            "code": "SIM-RWE-01",
            "date": "2026-10-29",
            "is_simulation": True,
            "badge_es": "SIMULACIÓN TÉCNICA ILUSTRATIVA · EJEMPLO CONCEPTUAL NO FACTURADO",
            "badge_en": "ILLUSTRATIVE TECHNICAL SIMULATION · CONCEPTUAL METHODOLOGY CASE",
            "title_es": "Diagnóstico de Sesgos en Efectividad Comparativa Cardiometabólica (iSGLT2 vs. iDPP4)",
            "title_en": "Bias Diagnostics in Cardiometabolic Comparative Effectiveness (SGLT2i vs. DPP4i)",
            "summary_es": "Escenario modelo LATAM sobre extracción EHR hipotética en DM2 de alto riesgo CV: demuestra cómo un criterio médico clínico corrige baches de dispensación por demoras EPS (>15d), confusión por peor TFG basal en iSGLT2 y error de tiempo inmortal al intensificar manejo.",
            "summary_en": "Conceptual LATAM EHR scenario in high-CV-risk T2D: illustrates how clinical criteria distinguish payer authorization delays from true non-persistence, adjust for baseline eGFR channeling in SGLT2i starters, and anchor therapy intensification index dates.",
            "bias_es": "Intervención metodológica aplicada: sensibilidad de PDC en ventanas de 30 / 60 / 90 días, pre-especificación de puntaje de propensión (TFG basal, HbA1c, diuréticos) y normalización auditable de unidades de laboratorio.",
            "bias_en": "Methodological protocol: PDC sensitivity across 30/60/90-day grace periods, propensity-score pre-specification (baseline eGFR, HbA1c, diuretics), and auditable unit standardization.",
            "bars": [],
            "citation": "Escenario metodológico conceptual con datos hipotéticos (sin datos de pacientes).",
            "citation_en": "Conceptual methodological scenario using hypothetical data (no patient data).",
            "links": [],
        },
    ]


def parse_page_for_portfolio(page: dict[str, Any]) -> dict[str, Any]:
    page_id = page["id"]
    props = page.get("properties", {})
    id_lote = get_page_prop_text(props.get("ID_Lote", {})) or page_id
    fuente_id = sanitize_single_line(get_page_prop_text(props.get("Fuente_ID", {}))) or id_lote
    linea = get_page_prop_text(props.get("Linea_Contenido", {})) or "Real-World Evidence"
    li_pdf = get_page_prop_text(props.get("URL_PDF_Carrusel", {}))
    ig_pdf = get_page_prop_text(props.get("URL_PDF_IG", {}))
    canales = [c.get("name", "") for c in props.get("Canal", {}).get("multi_select", [])]
    dt_obj = props.get("Fecha_Publicacion", {}).get("date")
    pub_date = (dt_obj or {}).get("start") or str(page.get("last_edited_time", ""))[:10]

    blocks = get_all_block_children(page_id)
    sections: dict[str, list[str]] = {}
    cur_h = "_ROOT_"
    for blk in blocks:
        bt = blk.get("type")
        if bt in {"heading_1", "heading_2", "heading_3"}:
            cur_h = extract_plain_text(blk.get(bt, {}).get("rich_text", [])).strip()
            sections.setdefault(cur_h, [])
            continue
        bo = blk.get(bt, {})
        if isinstance(bo, dict) and "rich_text" in bo:
            t = extract_plain_text(bo.get("rich_text", [])).strip()
            if t:
                sections.setdefault(cur_h, []).append(t)

    def sec(substr: str) -> str:
        for h, chunks in sections.items():
            if substr.lower() in h.lower():
                return "\n".join(chunks)
        return ""

    slides_kv = parse_kv_lines(sec("Guion Slides Carrusel") or sec("Slides Carrusel"))
    canva_kv = parse_kv_lines(sec("Guion Canva Instagram") or sec("CANVA_INSTAGRAM_ES"))
    copy_es = sanitize_single_line(sec("Copy Carrusel LinkedIn"))
    post_en = sanitize_single_line(sec("LinkedIn Post (EN)"))

    links: list[dict[str, Any]] = []
    if li_pdf:
        links.append({"label_es": "PDF LinkedIn (EN)", "label_en": "LinkedIn PDF (EN)", "url": li_pdf, "primary": True})
    if ig_pdf:
        links.append({"label_es": "PDF Instagram (ES)", "label_en": "Instagram PDF (ES)", "url": ig_pdf, "primary": not bool(li_pdf)})
    if ig_pdf or "Instagram" in canales:
        links.append({"label_es": "Ver en Instagram (@dr.lucasgonzalezg)", "label_en": "View on Instagram (@dr.lucasgonzalezg)", "url": INSTAGRAM_PROFILE_URL, "primary": False})

    seeds = _curated_seeds()
    if fuente_id in seeds:
        entry = json.loads(json.dumps(seeds[fuente_id], ensure_ascii=False))
        if pub_date:
            entry["date"] = pub_date
        entry["links"] = links
        return entry

    title_es = sanitize_single_line(
        f"{canva_kv.get('P1_TITULO_AZUL', '')} {canva_kv.get('P1_TITULO_BLANCO', '')}".strip()
        or canva_kv.get("CANVA_TITULO", "")
        or slides_kv.get("SLIDE_1_TITULO", "")
        or id_lote
    )
    title_en = sanitize_single_line(slides_kv.get("SLIDE_1_TITULO", "") or title_es)
    summary_es = sanitize_single_line(canva_kv.get("P3_BULLET_1", "") or copy_es[:260] or slides_kv.get("SLIDE_3_CUERPO", ""))
    summary_en = sanitize_single_line(slides_kv.get("SLIDE_3_CUERPO", "") or post_en[:260] or summary_es)
    bias_es = sanitize_single_line(
        " ".join(x for x in (canva_kv.get("P5_BULLET_1", ""), canva_kv.get("P5_BULLET_2", "")) if x)
        or slides_kv.get("SLIDE_4_CUERPO", "")
    )
    bias_en = sanitize_single_line(slides_kv.get("SLIDE_4_CUERPO", "") or bias_es)
    citation = sanitize_single_line(canva_kv.get("P6_CITA", "") or slides_kv.get("REFERENCIA_PIE", "") or fuente_id)

    bars: list[dict[str, Any]] = []
    pct1 = parse_pct(canva_kv.get("P4_BARRA_1_PCT"))
    pct2 = parse_pct(canva_kv.get("P4_BARRA_2_PCT"))
    if pct1 is not None and pct2 is not None:
        bars = [
            {"label_es": sanitize_single_line(canva_kv.get("P4_BULLET_1", f"{fuente_id} — Serie A"))[:60], "label_en": f"{fuente_id} — Metric A", "pct": pct1},
            {"label_es": sanitize_single_line(canva_kv.get("P4_BULLET_2", f"{fuente_id} — Serie B"))[:60], "label_en": f"{fuente_id} — Metric B", "pct": pct2},
        ]

    return {
        "id": fuente_id,
        "category": "evidencia",
        "code": fuente_id,
        "date": pub_date or "2026-12-14",
        "badge_es": f"{linea} · Dual LinkedIn (EN) / Instagram (ES)",
        "badge_en": f"{linea} · Dual LinkedIn (EN) / Instagram (ES)",
        "title_es": title_es,
        "title_en": title_en,
        "summary_es": summary_es,
        "summary_en": summary_en,
        "bias_es": bias_es,
        "bias_en": bias_en,
        "bars": bars,
        "citation": citation,
        "links": links,
    }


def build_portfolio_payload() -> dict[str, Any]:
    pages = query_all_db(
        EDITORIAL_DB_ID,
        {
            "or": [
                {"property": "Estado_Aprobacion", "select": {"equals": "PDF Generado"}},
                {"property": "Estado_Aprobacion", "select": {"equals": "Programado"}},
                {"property": "Estado_Aprobacion", "select": {"equals": "Publicado"}},
            ]
        },
    )
    live_entries = [parse_page_for_portfolio(pg) for pg in pages]
    live_entries.sort(key=lambda e: e.get("date", ""), reverse=True)

    seen_ids = {e["id"] for e in live_entries}
    catalog = list(live_entries)
    for static_item in _static_tail_entries():
        if static_item["id"] not in seen_ids:
            catalog.append(static_item)

    today_str = max([e.get("date", "2026-12-17") for e in catalog] + ["2026-12-17"])
    meta = {
        "updated_at": today_str,
        "source": "Pulso RWE · Archivo público verificable",
        "instagram_url": INSTAGRAM_PROFILE_URL,
    }
    payload = {"meta": meta, "deliverables": catalog}

    serialized = json.dumps(payload, ensure_ascii=False)
    assert "canva.com" not in serialized.lower(), "Blocked: Canva URL leaked into catalog."
    assert "drive/folders" not in serialized.lower(), "Blocked: Drive folder link leaked into catalog."
    assert "00_ground_truth" not in serialized.lower(), "Blocked: internal filename leaked into catalog."
    assert "notion db" not in serialized.lower(), "Blocked: internal Notion DB reference leaked into catalog."

    return {
        "meta": meta,
        "deliverables": catalog,
        "live_count": len(live_entries),
    }


def inject_portfolio_html(html_txt: str, meta: dict[str, Any], catalog: list[dict[str, Any]]) -> str:
    marker_re = re.compile(r"/\* DELIVERABLES_DATA_START \*/[\s\S]*?/\* DELIVERABLES_DATA_END \*/")
    assert marker_re.search(html_txt), "Missing DELIVERABLES_DATA markers in index.html"
    injected = (
        "/* DELIVERABLES_DATA_START */\n"
        f"    const DELIVERABLES_META = {json.dumps(meta, indent=6, ensure_ascii=False)};\n"
        f"    const DELIVERABLES_CATALOG = {json.dumps(catalog, indent=6, ensure_ascii=False)};\n"
        "    /* DELIVERABLES_DATA_END */"
    )
    updated_html = marker_re.sub(lambda _: injected, html_txt, count=1)

    scripts = re.findall(r"<script>([\s\S]*?)</script>", updated_html)
    assert len(scripts) == 1, "Expected exactly one inline <script> block."
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as jsf:
        jsf.write(scripts[0])
        js_tmp = jsf.name
    try:
        subprocess.run(["node", "--check", js_tmp], check=True)
    finally:
        if os.path.exists(js_tmp):
            os.remove(js_tmp)
    return updated_html


def cmd_sync_portfolio(repo_root: Path) -> None:
    res = build_portfolio_payload()
    meta = res["meta"]
    catalog = res["deliverables"]
    live_count = res["live_count"]
    payload = {"meta": meta, "deliverables": catalog}

    json_path = repo_root / "pulso_rwe_deliverables.json"
    html_path = repo_root / "index.html"
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    html_txt = html_path.read_text(encoding="utf-8")
    updated_html = inject_portfolio_html(html_txt, meta, catalog)
    html_path.write_text(updated_html, encoding="utf-8")
    print(f"OK sync-portfolio: {len(catalog)} entregables ({live_count} vivos de Notion).")


def cmd_weekly_summary() -> None:
    tareas = query_all_db(TAREAS_DB_ID)
    editorial = query_all_db(EDITORIAL_DB_ID)
    temas = query_all_db(BANCO_TEMAS_DB_ID)
    crm = query_all_db(CRM_DB_ID)

    # 1. Resumen por Eje (DB1)
    eje_stats: dict[str, dict[str, int]] = {}
    for row in tareas:
        p = row.get("properties", {})
        eje = get_page_prop_text(p.get("Eje", {})) or "Sin Eje"
        estado = get_page_prop_text(p.get("Estado", {})) or "Backlog"
        prio = bool(p.get("Prioridad_Semanal", {}).get("checkbox"))
        st = eje_stats.setdefault(eje, {"total": 0, "activas": 0, "revision": 0, "hecho": 0, "prio_sem": 0})
        st["total"] += 1
        if estado in {"En Progreso", "Backlog"}:
            st["activas"] += 1
        elif estado == "En Revisión":
            st["revision"] += 1
        elif estado == "Hecho":
            st["hecho"] += 1
        if prio and estado != "Hecho":
            st["prio_sem"] += 1

    # 2. Editorial + Banco de Temas (solo activos; descuenta automáticamente temas ya redactados en DB2)
    ed_counts: dict[str, int] = {}
    ed_fuente_ids: set[str] = set()
    ready_lotes: list[str] = []
    for row in editorial:
        props_ed = row.get("properties", {})
        est = get_page_prop_text(props_ed.get("Estado_Aprobacion", {})) or "Borrador"
        ed_counts[est] = ed_counts.get(est, 0) + 1
        fid_ed = get_page_prop_text(props_ed.get("Fuente_ID", {})).strip().upper()
        if fid_ed:
            ed_fuente_ids.add(fid_ed)
            ed_fuente_ids.add(fid_ed.replace("PMID:", "").strip())
        if est == "Copy Aprobado":
            lote_name = get_page_prop_text(props_ed.get("ID_Lote", {})) or row.get("id", "")[:8]
            ready_lotes.append(lote_name)

    tema_counts: dict[str, int] = {}
    for row in temas:
        props_tm = row.get("properties", {})
        est = get_page_prop_text(props_tm.get("Estado", {})) or "Idea"
        if est == "Descartado":
            continue
        if est == "Validado":
            fid_tm = get_page_prop_text(props_tm.get("Fuente_ID", {})).strip().upper()
            if fid_tm and (fid_tm in ed_fuente_ids or fid_tm.replace("PMID:", "").strip() in ed_fuente_ids):
                continue
        tema_counts[est] = tema_counts.get(est, 0) + 1

    # 3. CRM (separar ESTRATEGICO vs PROSPECTO outbound real)
    def _business_days_since(iso_date: str) -> int | None:
        if not iso_date:
            return None
        try:
            d0 = datetime.strptime(iso_date[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
        d1 = datetime.now(timezone.utc).date()
        if d1 <= d0:
            return 0
        days = 0
        cur = d0
        while cur < d1:
            cur = date.fromordinal(cur.toordinal() + 1)
            if cur.weekday() < 5:
                days += 1
        return days

    crm_pipes: dict[str, dict[str, Any]] = {}
    out_states: dict[str, int] = {}
    fu1_due = 0
    fu2_due = 0
    contacted_total = 0
    solicitud_activa = 0
    rebotados = 0
    for row in crm:
        p = row.get("properties", {})
        tipo_reg = get_page_prop_text(p.get("Tipo_Registro", {}))
        estado_out = get_page_prop_text(p.get("Estado", {}))
        is_prospecto = (tipo_reg == "PROSPECTO") or (tipo_reg == "" and bool(estado_out))
        if is_prospecto:
            st_key = estado_out or "SIN_ESTADO"
            out_states[st_key] = out_states.get(st_key, 0) + 1
            if st_key in {"CONTACTADO_1", "FOLLOWUP_1", "FOLLOWUP_2", "SOLICITUD_ACTIVA", "CERRADO_SIN_RESPUESTA"}:
                contacted_total += 1
            if st_key == "SOLICITUD_ACTIVA":
                solicitud_activa += 1
            if st_key == "REBOTADO":
                rebotados += 1
            if st_key == "CONTACTADO_1":
                dt_s = (p.get("Fecha_Envio_1", {}).get("date") or {}).get("start") or ""
                bd = _business_days_since(dt_s)
                if bd is not None and bd >= 4:
                    fu1_due += 1
            elif st_key == "FOLLOWUP_1":
                dt_s = (p.get("Fecha_FollowUp_1", {}).get("date") or {}).get("start") or ""
                bd = _business_days_since(dt_s)
                if bd is not None and bd >= 6:
                    fu2_due += 1
        else:
            pipe = get_page_prop_text(p.get("Pipeline", {})) or "Estrategia"
            etapa = get_page_prop_text(p.get("Etapa", {})) or "Identificado"
            val = p.get("Valor_Estimado_USD", {}).get("number") or 0
            prob = p.get("Probabilidad_Pct", {}).get("number")
            cp = crm_pipes.setdefault(pipe, {"n": 0, "usd": 0.0, "usd_pond": 0.0, "activas": 0})
            cp["n"] += 1
            if etapa not in {"Descartado", "Ganado / Oferta"}:
                cp["activas"] += 1
                fval = float(val)
                cp["usd"] += fval
                cp["usd_pond"] += fval * (float(prob) if prob is not None else 0.0)

    now_utc = datetime.now(timezone.utc)
    now_str = now_utc.strftime("%Y-%m-%d %H:%M UTC")
    sso_days = (date(2027, 2, 11) - now_utc.date()).days
    lines = [f"{SUMMARY_PREFIX} (Actualizado: {now_str})"]
    for eje_name in sorted(eje_stats.keys()):
        s = eje_stats[eje_name]
        alerta = " [ALERTA >3 prioridades]" if s["prio_sem"] > 3 else ""
        lines.append(
            f"• {eje_name}: {s['activas']} activas · {s['revision']} en revisión · {s['hecho']} hechas · Prioridades semana={s['prio_sem']}/3{alerta}"
        )

    ed_str = ", ".join(f"{k}:{v}" for k, v in sorted(ed_counts.items())) or "sin lotes"
    tm_str = ", ".join(f"{k}:{v}" for k, v in sorted(tema_counts.items())) or "sin temas activos"
    val_ready = tema_counts.get("Validado", 0)
    ready_str = f" | Listos carrusel: {', '.join(sorted(ready_lotes))}" if ready_lotes else ""
    lines.append(
        f"• Editorial (DB2): {ed_str}{ready_str} | Banco activos: {tm_str}"
        + (f" ({val_ready} listos para redactar)" if val_ready else "")
    )

    if out_states:
        out_str = ", ".join(f"{k}:{v}" for k, v in sorted(out_states.items()))
        resp_rate = f"{(solicitud_activa / contacted_total) * 100:.0f}%" if contacted_total else "0%"
        bounce_rate = f"{(rebotados / (contacted_total + rebotados)) * 100:.0f}%" if (contacted_total + rebotados) else "0%"
        lines.append(
            f"• Outbound B2B (DB3): {out_str} | Respuesta: {resp_rate} · Rebotes: {bounce_rate} · FU1 venc.: {fu1_due} · FU2 venc.: {fu2_due}"
        )

    crm_parts: list[str] = []
    for k, v in sorted(crm_pipes.items()):
        if v["usd"] == 0:
            crm_parts.append(f"{k} ({v['activas']} activas)")
        else:
            crm_parts.append(
                f"{k} ({v['activas']} activas · ${int(round(v['usd']))} USD bruto / ${int(round(v['usd_pond']))} USD pond.)"
            )
    if crm_parts:
        lines.append("• Frentes Estratégicos (DB3): " + " · ".join(crm_parts))

    lines.append(f"• Hitos críticos: Cierre SSO (11/02/2027) en {sso_days} días · Ciclo Outbound: martes")

    summary_text = "\n".join(lines)[:1950]

    # Buscar callout existente para actualizar in-place
    existing_block_id = None
    for blk in get_all_block_children(ROOT_PAGE_ID):
        if blk.get("type") == "callout":
            txt = extract_plain_text(blk.get("callout", {}).get("rich_text", []))
            if txt.startswith(SUMMARY_PREFIX):
                existing_block_id = blk["id"]
                break

    callout_body = {
        "rich_text": [{"type": "text", "text": {"content": summary_text}}],
        "icon": {"type": "emoji", "emoji": "📊"},
        "color": "blue_background",
    }
    if existing_block_id:
        notion_request("PATCH", f"/blocks/{existing_block_id}", {"callout": callout_body})
        print(f"OK weekly-summary updated in-place: {existing_block_id}")
    else:
        notion_request(
            "PATCH",
            f"/blocks/{ROOT_PAGE_ID}/children",
            {"children": [{"object": "block", "type": "callout", "callout": callout_body}]},
        )
        print("OK weekly-summary created in Notion Root.")


def _fetch_raw(url: str, retries: int = 3) -> bytes:
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "PharmaOS-RWE-Radar/1.0 (lucasfegonz@gmail.com)"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _fetch_json(url: str) -> dict[str, Any]:
    return json.loads(_fetch_raw(url).decode("utf-8"))


def _existing_fuente_ids() -> set[str]:
    seen: set[str] = {"PMID:43126253", "PMID:43173026", "NCT00344513"}
    for db_id in (EDITORIAL_DB_ID, BANCO_TEMAS_DB_ID):
        for pg in query_all_db(db_id):
            fid = get_page_prop_text(pg.get("properties", {}).get("Fuente_ID", {})).strip().upper()
            if fid:
                seen.add(fid)
                seen.add(fid.replace("PMID:", "").strip())
    return seen


PUBMED_NOT_NOISE = (
    ' NOT (survey[Title] OR questionnaire[Title] OR "cross-sectional"[Title] OR pregnancy[Title] '
    'OR maternal[Title] OR offspring[Title] OR pediatric*[Title] OR children[Title] OR neonatal[Title] '
    'OR "case report"[Title] OR mice[Title/Abstract] OR murine[Title/Abstract] OR ophthalmic[Title] '
    'OR retinal[Title] OR "abstract supplement"[Title])'
)

OFF_TOPIC_TITLE_RE = re.compile(
    r"\b(?:survey|questionnaire|maternal|pregnancy|offspring|pediatric|children|neonatal|adolescent|"
    r"ophthalmic|retinal|mice|murine|in\s+vitro|hedonic|qualitative|experiences\s+of\s+healthcare|protocol\s+for\s+a)\b",
    re.IGNORECASE,
)


def _is_off_topic_candidate(title: str, abstract: str) -> bool:
    if len(abstract.strip()) < 80:
        return True
    if OFF_TOPIC_TITLE_RE.search(title or ""):
        return True
    return False


def _classify_candidate(title: str, abstract: str, pub_types: list[str], source: str) -> tuple[str, str, int]:
    blob = f"{title} {abstract} {' '.join(pub_types)}".lower()
    is_ct_obs = (
        source == "ClinicalTrials"
        and any(pt.upper() == "OBSERVATIONAL" for pt in pub_types)
        and "registry" not in title.lower()
    )
    if source == "ClinicalTrials" and not is_ct_obs:
        tipo = "Ensayo Clínico / Registro"
    elif "target trial" in blob or "emulation" in blob:
        tipo = "Emulación Ensayo Objetivo"
    elif "systematic review" in blob or "meta-analysis" in blob:
        tipo = "Revisión Sistemática / Meta-análisis"
    elif re.search(r"\b(?:ich\s*m14|fda|ema|pmda|regulatory\s+guideline)\b", blob):
        tipo = "Guía Regulatoria (ICH/FDA/EMA)"
    elif "safety" in blob or "adverse" in blob or "pharmacovigilance" in blob:
        tipo = "Farmacoepidemiología / Seguridad"
    else:
        tipo = "Cohorte Observacional"

    if any(k in blob for k in ("renal", "ckd", "egfr", "kidney", "nephro")):
        area = "Renal / ERC"
    elif any(k in blob for k in ("heart failure", "hfpef", "hfref", "gdmt")):
        area = "Insuficiencia Cardíaca"
    elif any(k in blob for k in ("ich m14", "fitness-for-use", "target trial", "immortal time", "propensity", "active comparator", "regulatory")):
        area = "Metodología RWE / Regulatoria"
    elif any(k in blob for k in ("tirzepatide", "semaglutide", "glp-1", "obesity", "incretin")):
        area = "Obesidad / GLP-1 / GIP"
    elif any(k in blob for k in ("longevity", "healthspan", "aging", "sarcopenia")):
        area = "Longevidad Basada en Evidencia"
    else:
        area = "Cardiometabólico / CKM"

    score = 2
    if any(k in blob for k in ("real-world", "target trial", "observational", "cohort", "ich m14", "propensity")):
        score += 1
    if any(k in blob for k in ("sglt2", "glp-1", "tirzepatide", "semaglutide", "ckd", "cardiometabolic", "heart failure", "finerenone")):
        score += 1
    if tipo in {"Emulación Ensayo Objetivo", "Revisión Sistemática / Meta-análisis", "Guía Regulatoria (ICH/FDA/EMA)"}:
        score += 1
    return tipo, area, min(5, max(1, score))


def _check_europepmc_oa(pmids: list[str]) -> dict[str, str]:
    clean = sorted({p.strip() for p in pmids if p and p.strip().isdigit()})
    if not clean:
        return {}
    oa_map: dict[str, str] = {}
    for i in range(0, len(clean), 20):
        chunk = clean[i : i + 20]
        id_clause = " OR ".join(f"EXT_ID:{p}" for p in chunk)
        url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urllib.parse.urlencode({
            "query": f"({id_clause}) AND SRC:MED AND OPEN_ACCESS:y",
            "format": "json",
            "resultType": "lite",
            "pageSize": 25,
        })
        try:
            data = _fetch_json(url)
            for item in data.get("resultList", {}).get("result", []):
                pmid = str(item.get("pmid") or "").strip()
                pmcid = str(item.get("pmcid") or "").strip()
                if pmid and pmcid:
                    oa_map[pmid] = pmcid
        except Exception as exc:
            print(f"WARN Europe PMC OA check falló: {exc}", file=sys.stderr)
        if i + 20 < len(clean):
            time.sleep(0.6)
    return oa_map


def _scan_pubmed_query(query_name: str, term: str, retmax: int) -> list[dict[str, Any]]:
    esearch = (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
        + urllib.parse.urlencode({
            "db": "pubmed",
            "term": term,
            "retmax": retmax,
            "sort": "pub+date",
            "retmode": "json",
            "tool": "pharma_os_radar",
            "email": "lucasfegonz@gmail.com",
        })
    )
    pmids = _fetch_json(esearch).get("esearchresult", {}).get("idlist", [])
    if not pmids:
        return []
    time.sleep(0.55)
    efetch = (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?"
        + urllib.parse.urlencode({
            "db": "pubmed",
            "id": ",".join(pmids),
            "retmode": "xml",
            "tool": "pharma_os_radar",
            "email": "lucasfegonz@gmail.com",
        })
    )
    xml_bytes = _fetch_raw(efetch)
    root = ET.fromstring(xml_bytes)
    out: list[dict[str, Any]] = []
    for art in root.findall(".//PubmedArticle"):
        pmid = (art.findtext(".//MedlineCitation/PMID") or "").strip()
        if not pmid:
            continue
        title = sanitize_single_line("".join(art.find(".//ArticleTitle").itertext()) if art.find(".//ArticleTitle") is not None else "")
        journal = sanitize_single_line(art.findtext(".//Journal/ISOAbbreviation") or art.findtext(".//Journal/Title") or "PubMed")
        year = (art.findtext(".//JournalIssue/PubDate/Year") or art.findtext(".//JournalIssue/PubDate/MedlineDate") or "2026")[:4]
        abs_parts = [sanitize_single_line("".join(el.itertext())) for el in art.findall(".//Abstract/AbstractText")]
        abstract = " ".join(p for p in abs_parts if p)
        if _is_off_topic_candidate(title, abstract):
            continue
        pub_types = [sanitize_single_line(pt.text or "") for pt in art.findall(".//PublicationTypeList/PublicationType")]
        tipo, area, score = _classify_candidate(title, abstract, pub_types, "PubMed")
        out.append({
            "source": "PubMed",
            "fuente_id": f"PMID:{pmid}",
            "pmid_raw": pmid,
            "fuente_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "title": title[:180],
            "journal": journal,
            "year": year,
            "tipo_estudio": tipo,
            "area_terapeutica": area,
            "score": score,
            "consulta_radar": query_name,
            "resumen": f"{journal} ({year}). {abstract[:380]}".strip(),
        })
    return out


def _scan_clinicaltrials_query(query_name: str, term: str, retmax: int) -> list[dict[str, Any]]:
    url = "https://clinicaltrials.gov/api/v2/studies?" + urllib.parse.urlencode({
        "query.term": term,
        "pageSize": retmax,
        "sort": "LastUpdatePostDate:desc",
        "format": "json",
    })
    data = _fetch_json(url)
    out: list[dict[str, Any]] = []
    for st in data.get("studies", []):
        ps = st.get("protocolSection", {})
        ident = ps.get("identificationModule", {})
        nct = (ident.get("nctId") or "").strip()
        if not nct:
            continue
        title = sanitize_single_line(ident.get("briefTitle") or ident.get("officialTitle") or nct)
        status_mod = ps.get("statusModule", {})
        status = status_mod.get("overallStatus", "")
        start_d = (status_mod.get("startDateStruct") or {}).get("date", "")
        upd_d = (status_mod.get("lastUpdatePostDateStruct") or {}).get("date", "")
        year_raw = start_d[:4] or upd_d[:4] or str(date.today().year)
        year = year_raw if re.match(r"^\d{4}$", year_raw) else str(date.today().year)
        design = ps.get("designModule", {}).get("studyType", "")
        sponsor = ps.get("sponsorCollaboratorsModule", {}).get("leadSponsor", {}).get("name", "")
        summary = sanitize_single_line(ps.get("descriptionModule", {}).get("briefSummary") or "")
        if _is_off_topic_candidate(title, summary):
            continue
        tipo, area, score = _classify_candidate(title, f"{design} {summary}", [design], "ClinicalTrials")
        out.append({
            "source": "ClinicalTrials",
            "fuente_id": nct.upper(),
            "pmid_raw": nct.upper(),
            "fuente_url": f"https://clinicaltrials.gov/study/{nct}",
            "title": title[:180],
            "journal": sponsor or "ClinicalTrials.gov",
            "year": year,
            "tipo_estudio": tipo,
            "area_terapeutica": area,
            "score": score,
            "consulta_radar": query_name,
            "resumen": f"{design} ({status}, {year}) · {sponsor}. {summary[:340]}".strip(),
        })
    return out


def cmd_scan_literature(per_query: int = 4, limit: int = 6, dry_run: bool = False) -> None:
    existing = _existing_fuente_ids()
    candidates: list[dict[str, Any]] = []

    pm_queries = [
        (
            "RWE Cardiometabólico / CKM",
            '("real-world"[Title/Abstract] OR "observational cohort"[Title/Abstract] OR "nationwide cohort"[Title/Abstract] OR "propensity score"[Title/Abstract] OR "electronic health record*"[Title/Abstract]) '
            'AND (SGLT2*[Title/Abstract] OR "GLP-1"[Title/Abstract] OR tirzepatide[Title/Abstract] OR semaglutide[Title/Abstract] OR finerenone[Title/Abstract] OR cardiometabolic[Title/Abstract] OR "chronic kidney disease"[Title/Abstract] OR "heart failure"[Title/Abstract]) '
            'AND ("2025"[PDAT] : "2027"[PDAT])' + PUBMED_NOT_NOISE,
        ),
        (
            "Target Trial Emulation",
            '("target trial"[Title/Abstract] OR "active-comparator new-user"[Title/Abstract] OR "new-user design"[Title/Abstract]) '
            'AND (diabetes[Title/Abstract] OR "heart failure"[Title/Abstract] OR "chronic kidney"[Title/Abstract] OR SGLT2*[Title/Abstract] OR "GLP-1"[Title/Abstract] OR tirzepatide[Title/Abstract] OR statin*[Title/Abstract] OR antihypertensive*[Title/Abstract] OR cardiometabolic[Title/Abstract]) '
            'AND ("2025"[PDAT] : "2027"[PDAT])' + PUBMED_NOT_NOISE,
        ),
        (
            "ICH M14 / Seguridad RWD",
            '("ICH M14"[All Fields] OR ("real-world evidence"[Title/Abstract] AND ("regulatory"[Title/Abstract] OR "pharmacoepidemiology"[Title/Abstract] OR "drug safety"[Title/Abstract] OR "post-marketing"[Title/Abstract] OR "external validity"[Title/Abstract] OR "immortal time"[Title/Abstract] OR "confounding by indication"[Title/Abstract]))) '
            'AND ("2025"[PDAT] : "2027"[PDAT])' + PUBMED_NOT_NOISE,
        ),
    ]
    for idx_q, (qname, qterm) in enumerate(pm_queries):
        if idx_q > 0:
            time.sleep(0.65)
        try:
            candidates.extend(_scan_pubmed_query(qname, qterm, per_query))
        except Exception as exc:
            print(f"WARN PubMed query {qname} falló: {exc}", file=sys.stderr)

    try:
        candidates.extend(
            _scan_clinicaltrials_query(
                "Registros & Trials CKM",
                '(SGLT2 OR "GLP-1" OR tirzepatide OR semaglutide OR finerenone OR "heart failure" OR "chronic kidney disease") AND AREA[StudyType]OBSERVATIONAL AND AREA[StartDate]RANGE[2023-01-01,MAX]',
                per_query,
            )
        )
    except Exception as exc:
        print(f"WARN ClinicalTrials.gov query falló: {exc}", file=sys.stderr)

    # Enriquecimiento Europe PMC Open Access para priorizar artículos con texto completo
    pm_ids = [c["pmid_raw"] for c in candidates if c.get("source") == "PubMed"]
    oa_map = _check_europepmc_oa(pm_ids)
    for c in candidates:
        if c.get("source") == "PubMed":
            pmcid = oa_map.get(c["pmid_raw"])
            if pmcid:
                c["pmcid"] = pmcid
                c["score"] = min(5, int(c["score"]) + 1)
                c["resumen"] = f"[OA Full-Text: {pmcid}] " + c["resumen"]
            else:
                c["resumen"] = "[Abstract only] " + c["resumen"]
        else:
            c["resumen"] = "[Protocol CT.gov] " + c["resumen"]

    deduped: list[dict[str, Any]] = []
    local_seen: set[str] = set(existing)
    for c in candidates:
        key = c["fuente_id"].upper()
        raw = c["pmid_raw"].upper()
        if key in local_seen or raw in local_seen:
            continue
        if c["score"] < 3:
            continue
        local_seen.add(key)
        local_seen.add(raw)
        deduped.append(c)

    query_order = [
        "ICH M14 / Seguridad RWD",
        "Target Trial Emulation",
        "RWE Cardiometabólico / CKM",
        "Registros & Trials CKM",
    ]
    buckets: dict[str, list[dict[str, Any]]] = {q: [] for q in query_order}
    for c in deduped:
        buckets.setdefault(c["consulta_radar"], []).append(c)
    for q in buckets:
        buckets[q].sort(key=lambda x: (bool(x.get("pmcid")), x["score"], x["year"]), reverse=True)

    selected: list[dict[str, Any]] = []
    while len(selected) < limit:
        added_round = False
        for q in list(buckets.keys()):
            if buckets[q]:
                selected.append(buckets[q].pop(0))
                added_round = True
                if len(selected) >= limit:
                    break
        if not added_round:
            break

    today_iso = date.today().isoformat()
    oa_count = sum(1 for item in selected if item.get("pmcid"))
    if not dry_run:
        for item in selected:
            notion_request(
                "POST",
                "/pages",
                {
                    "parent": {"database_id": BANCO_TEMAS_DB_ID},
                    "properties": {
                        "Titulo_Tema": {"title": [{"type": "text", "text": {"content": item["title"][:180]}}]},
                        "Fuente_ID": {"rich_text": [{"type": "text", "text": {"content": item["fuente_id"]}}]},
                        "Fuente_URL": {"url": item["fuente_url"]},
                        "Tipo_Estudio": {"select": {"name": item["tipo_estudio"]}},
                        "Area_Terapeutica": {"select": {"name": item["area_terapeutica"]}},
                        "Score_Relevancia": {"number": item["score"]},
                        "Estado": {"select": {"name": "Idea"}},
                        "Fecha_Hallazgo": {"date": {"start": today_iso}},
                        "Consulta_Radar": {"select": {"name": item["consulta_radar"]}},
                        "Resumen_Metodologico": {"rich_text": [{"type": "text", "text": {"content": item["resumen"][:1900]}}]},
                    },
                },
            )

    for item in selected:
        tag = f"OA:{item['pmcid']}" if item.get("pmcid") else item.get("source", "")
        print(f"  + {item['fuente_id']} | score={item['score']} | {tag} | {item['area_terapeutica']} | {item['title'][:80]}")
    print(
        f"OK scan-literature -> {len(candidates)} hallazgos, {len(selected)} nuevos "
        f"({oa_count} OA Full-Text) en Banco de Temas (dry_run={dry_run})."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Notion <-> GitHub Pages automation")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sync-portfolio")
    sub.add_parser("weekly-summary")
    p_scan = sub.add_parser("scan-literature")
    p_scan.add_argument("--per-query", type=int, default=4)
    p_scan.add_argument("--limit", type=int, default=6)
    p_scan.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.cmd == "sync-portfolio":
        cmd_sync_portfolio(Path(__file__).resolve().parents[2])
    elif args.cmd == "weekly-summary":
        cmd_weekly_summary()
    elif args.cmd == "scan-literature":
        cmd_scan_literature(per_query=args.per_query, limit=args.limit, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
