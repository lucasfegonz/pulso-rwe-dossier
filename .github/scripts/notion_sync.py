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
    if ptype == "email":
        return prop.get("email") or ""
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
    for bad_tok, msg in [
        ("blindada", "Blocked: Historia Clinica Blindada removed from public portfolio."),
        ("demo-sint", "Blocked: DEMO-SINT removed from public portfolio."),
        ("600+", "Blocked: aggregated 600+ prohibited by Ground Truth."),
        ("cero phi", "Blocked: Cero PHI prohibited."),
        ("zero phi", "Blocked: Zero PHI prohibited."),
        ("anti-phi", "Blocked: Anti-PHI prohibited."),
        ("tarifas exactas", "Blocked: Tarifas exactas prohibited."),
        ("hilo salud", "Blocked: Hilo Salud prohibited."),
    ]:
        assert bad_tok not in serialized.lower(), msg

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

    lines.append(f"• Hitos críticos: Cierre SSO (11/02/2027) en {sso_days} días · Ciclo Outbound: martes (borradores automáticos)")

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



# =====================================================================
# EDITORIAL, QA, SLIDES EN & CANVA ES PIPELINE (UNIFIED FROM DRIVE)
# =====================================================================

SLIDES_TEMPLATE_ID = "1OcUfCmz8o94BJQtM7VWesEdM2hXQ3tNSiqtYqATboyY"
DELIVERABLES_FOLDER_ID = "1jKQBpgY_AvjH5a6Ue_FwZEdDX3oFctjZ"
ARCHIVE_FOLDER_ID = "1xyImeEl3BRPv3Djs7MB4trUkFhJh18yS"
PULSO_RWE_FOLDER_ID = "19tNVYfKG51JrVgQKPNuD8tPlPor4YkgD"
CV_GT_DRIVE_URL = "https://drive.google.com/file/d/1uDT2j_wOHfFYreResiFQmnxFzX5FZbM5/view"
PORTFOLIO_URL = "https://lucasfegonz.github.io/pulso-rwe-dossier/"
OUTBOUND_FROM_EMAIL = "pulsorwe.contacto@gmail.com"

CANVA_IG_MASTER_ID = "DAHdtuxAiC0"

SLIDES_EN_KEYS = [
    ("SLIDE_1_TITULO", 45),
    ("SLIDE_1_SUBTITULO", 85),
    ("SLIDE_2_TITULO", 45),
    ("SLIDE_2_CUERPO", 150),
    ("SLIDE_3_TITULO", 45),
    ("SLIDE_3_CUERPO", 150),
    ("SLIDE_4_TITULO", 45),
    ("SLIDE_4_CUERPO", 150),
    ("SLIDE_5_TITULO", 45),
    ("SLIDE_5_CUERPO", 150),
    ("REFERENCIA_PIE", 95),
]

CANVA_ES_TEXT_KEYS = [
    ("CANVA_TITULO", 90),
    ("P1_TITULO_AZUL", 24),
    ("P1_TITULO_BLANCO", 80),
    ("P1_SUBTITULO", 140),
    ("P1_FUENTE", 55),
    ("P2_TITULO_OSCURO", 35),
    ("P2_TITULO_AZUL", 35),
    ("P2_BULLET_1", 185),
    ("P2_BULLET_2", 185),
    ("P3_TITULO_AZUL", 25),
    ("P3_TITULO_OSCURO", 45),
    ("P3_BULLET_1", 160),
    ("P3_BULLET_2", 160),
    ("P3_BULLET_3", 160),
    ("P4_TITULO", 55),
    ("P4_BULLET_1", 130),
    ("P4_BULLET_2", 130),
    ("P4_BULLET_3", 165),
    ("P5_TITULO_OSCURO", 35),
    ("P5_TITULO_AZUL", 35),
    ("P5_BULLET_1", 185),
    ("P5_BULLET_2", 185),
    ("P6_TITULO_OSCURO", 35),
    ("P6_TITULO_AZUL", 35),
    ("P6_BULLET_1", 185),
    ("P6_BULLET_2", 185),
    ("P6_CITA", 120),
]

LOCATOR_RE = re.compile(r"^PB[A-Za-z0-9_-]+-LB[A-Za-z0-9_-]+$")


def parse_batch_page(page: dict[str, Any]) -> dict[str, Any]:
    page_id = page["id"]
    props = page.get("properties", {})
    id_lote = get_page_prop_text(props.get("ID_Lote", {})) or page_id
    fuente_id = get_page_prop_text(props.get("Fuente_ID", {}))
    fuente_url = get_page_prop_text(props.get("Fuente_URL", {}))
    estado = get_page_prop_text(props.get("Estado_Aprobacion", {}))

    blocks = get_all_block_children(page_id)
    sections: dict[str, list[str]] = {}
    current_heading = "_ROOT_"
    for blk in blocks:
        btype = blk.get("type")
        if btype in {"heading_1", "heading_2", "heading_3"}:
            current_heading = extract_plain_text(blk.get(btype, {}).get("rich_text", [])).strip()
            sections.setdefault(current_heading, [])
            continue
        body_obj = blk.get(btype, {})
        if isinstance(body_obj, dict) and "rich_text" in body_obj:
            txt = extract_plain_text(body_obj.get("rich_text", [])).strip()
            if txt:
                sections.setdefault(current_heading, []).append(txt)

    def find_section(substr: str) -> str:
        for h, chunks in sections.items():
            if substr.lower() in h.lower():
                return "\n".join(chunks)
        return ""

    slides_raw = find_section("Guion Slides Carrusel") or find_section("Slides Carrusel")
    canva_raw = find_section("Guion Canva Instagram") or find_section("CANVA_INSTAGRAM_ES")
    linkedin_en = find_section("LinkedIn Post (EN)")
    copy_ig_es = find_section("Adaptación Técnica Instagram") or find_section("Instagram")

    slides_kv = parse_kv_lines(slides_raw)
    canva_kv = parse_kv_lines(canva_raw)

    warnings: list[str] = []
    slides_en: dict[str, str] = {}
    missing_slides: list[str] = []
    for key, limit in SLIDES_EN_KEYS:
        val = sanitize_single_line(slides_kv.get(key, ""))
        if not val:
            missing_slides.append(key)
        else:
            if len(val) > limit:
                warnings.append(f"{id_lote}: {key} excede {limit} chars ({len(val)})")
            slides_en[key] = val

    if missing_slides:
        raise RuntimeError(f"Lote {id_lote} incompleto en Slides EN: faltan {missing_slides}")
    if "pmid" not in slides_en["REFERENCIA_PIE"].lower() and "nct" not in slides_en["REFERENCIA_PIE"].lower():
        raise RuntimeError(f"Lote {id_lote}: REFERENCIA_PIE debe contener PMID o NCT verificable.")

    canva_es: dict[str, Any] = {}
    missing_canva: list[str] = []
    for key, limit in CANVA_ES_TEXT_KEYS:
        val = sanitize_single_line(canva_kv.get(key, ""))
        if not val:
            missing_canva.append(key)
        else:
            if len(val) > limit:
                warnings.append(f"{id_lote}: {key} excede {limit} chars ({len(val)})")
            canva_es[key] = val

    for bar_key in ("P4_BARRA_1_PCT", "P4_BARRA_2_PCT"):
        if bar_key not in canva_kv:
            missing_canva.append(bar_key)
        else:
            canva_es[bar_key] = parse_pct(canva_kv[bar_key])

    canva_complete = len(missing_canva) == 0
    if canva_complete:
        cita_low = canva_es["P6_CITA"].lower()
        if "pmid" not in cita_low and "nct" not in cita_low:
            warnings.append(f"{id_lote}: P6_CITA debería incluir PMID o NCT verificable.")

    return {
        "page_id": page_id,
        "id_lote": id_lote,
        "fuente_id": fuente_id,
        "fuente_url": fuente_url,
        "estado_aprobacion": estado,
        "slides_en": slides_en,
        "canva_es": canva_es,
        "canva_es_complete": canva_complete,
        "canva_es_missing_keys": missing_canva,
        "linkedin_post_en": linkedin_en,
        "copy_instagram_es": copy_ig_es,
        "canales": [c.get("name", "") for c in props.get("Canal", {}).get("multi_select", [])],
        "warnings": warnings,
    }


QA_FORBIDDEN_GT_PATTERNS = [
    (r"\b1[.,]?200\b", "Cifra SSO prohibida (1.200)"),
    (r"\b1[.,]?400\b", "Cifra SSO prohibida (1.400)"),
    (r"\b3[.,]?960\b", "Cifra SSO prohibida (3.960)"),
    (r"\b5[.,]?280\b", "Cifra SSO prohibida (5.280)"),
    (r"\b105\s*[-–]\s*110\b", "Cifra SSO prohibida (105-110)"),
    (r"75\s*%\s*(?:enrollment|reclutamiento)", "Métrica prohibida (75% enrollment)"),
    (r"\bhilo\s+salud\b", "Fuga de proyecto paralelo excluido (Hilo Salud)"),
    (r"\b(?:especialista|internista|cardi[oó]logo|epidemi[oó]logo)\b", "Título de especialista prohibido por Ground Truth"),
    (r"\b(?:ingl[eé]s\s*c1|c1\s*english|nivel\s*c1|nivel\s*c2)\b", "Nivel de inglés superior a B2 no respaldado"),
    (r"\btiktok\b", "Canal excluido explícitamente (TikTok)"),
    (r"\b600\s*\+", "Prohibido sumar 400+ y 200+ en 600+ (separar tamizaje y archivo)"),
    (r"00_ground_truth_cv", "Fuga de nombre de archivo interno en copy público"),
    (r"\b(?:cero|zero|0|anti)[-\s]*phi\b", "Prohibido usar Cero PHI / Anti-PHI en copy público (usar marco Ley 1581)"),
    (r"tarifas\s+exactas", "Prohibido usar Tarifas exactas (usar Tarifas de referencia en USD)"),
]

QA_CLICHE_PATTERNS = [
    r"\brevoluciona\w*\b",
    r"\bpotencia\w*\b",
    r"\blleva\s+al\s+siguiente\s+nivel\b",
    r"\bsoluci[oó]n\s+integral\b",
    r"\btransforma\s+tu\s+experiencia\b",
    r"\bm[aá]gic[oa]s?\b",
    r"\bdisruptiv[oa]s?\b",
    r"\bgame[-\s]*changer\b",
    r"\b100%\s*(?:efectiv|garantizad)[oa]\b",
]

QA_EN_SPANISH_STOPWORDS = re.compile(
    r"\b(?:para|seg[uú]n|sobre|entre|mediante|pacientes|cohorte|cl[ií]nica|estudio|sesgo|evidencia|datos)\b",
    re.IGNORECASE,
)
QA_ES_ENGLISH_STOPWORDS = re.compile(
    r"\b(?:patients|between|among|clinical|study|cohort|however|therefore|outcomes|confounding|treatment)\b",
    re.IGNORECASE,
)
QA_BIAS_TERMS = re.compile(
    r"(?:bias|confound|limitation|external\s+validity|heterogeneity|channeling|immortal\s+time|"
    r"sesgo|confusi[oó]n|limitaci[oó]n|validez\s+externa|heterogeneidad|canalizaci[oó]n|tiempo\s+inmortal)",
    re.IGNORECASE,
)
QA_DESIGN_TERMS = re.compile(
    r"(?:cohort|trial|emulation|systematic\s+review|meta-analysis|registry|observational|guideline|primary|"
    r"cohorte|ensayo|emulaci[oó]n|revisi[oó]n\s+sistem[aá]tica|registro|observacional|gu[ií]a|desenlace)",
    re.IGNORECASE,
)


def run_scientific_qa(batch: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = list(batch.get("warnings", []))

    fuente_id = (batch.get("fuente_id") or "").strip()
    slides_en = batch.get("slides_en") or {}
    canva_es = batch.get("canva_es") or {}
    linkedin_en = batch.get("linkedin_post_en") or ""
    copy_ig = batch.get("copy_instagram_es") or ""
    canales = batch.get("canales") or []

    if any("tiktok" in c.lower() for c in canales):
        errors.append("Canal prohibido detectado en DB2: TikTok.")

    ref_pie = slides_en.get("REFERENCIA_PIE", "")
    if not re.search(r"(?:PMID|NCT|ICH)", f"{fuente_id} {ref_pie}", re.IGNORECASE):
        errors.append("Falta identificador verificable (PMID / NCT / ICH) en Fuente_ID o REFERENCIA_PIE.")

    # Revisar texto completo contra Ground Truth y clichés
    all_chunks = [
        ("slides_en", " ".join(str(v) for v in slides_en.values())),
        ("canva_es", " ".join(str(v) for v in canva_es.values() if v is not None)),
        ("linkedin_post_en", linkedin_en),
        ("copy_instagram_es", copy_ig),
    ]
    combined = "\n".join(txt for _, txt in all_chunks if txt)

    for pat, msg in QA_FORBIDDEN_GT_PATTERNS:
        if re.search(pat, combined, re.IGNORECASE):
            errors.append(msg)

    # ICH-GCP solo puede citarse como en curso / pendiente
    for m in re.finditer(r"ich[-\s]*gcp[^.\n]{0,60}", combined, re.IGNORECASE):
        seg = m.group(0)
        if re.search(r"(?:certificad[oa]|obtenid[oa]|vigente|completad[oa]|completed|certified)", seg, re.IGNORECASE):
            if not re.search(r"(?:en\s+curso|in\s+progress|pendiente|pending|objetivo|no\s+complet)", seg, re.IGNORECASE):
                errors.append("Mención de ICH-GCP como completado/certificado viola Ground Truth (sigue en curso).")

    for pat in QA_CLICHE_PATTERNS:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            errors.append(f"Lenguaje promocional/cliché prohibido: {m.group(0)!r}")

    if "canva.com" in f"{linkedin_en} {copy_ig}".lower():
        warnings.append("Copy público contiene URL interna de canva.com.")

    # Separación estricta de idioma: Slides EN
    slides_blob = " ".join(str(v) for k, v in slides_en.items() if k != "REFERENCIA_PIE")
    if re.search(r"[áéíóúñ¿¡ÁÉÍÓÚÑ]", slides_blob):
        errors.append("Slides EN contiene tildes o signos del español.")
    es_hits = QA_EN_SPANISH_STOPWORDS.findall(slides_blob)
    if len(es_hits) >= 2:
        errors.append(f"Slides EN contiene términos en español: {sorted(set(es_hits))[:4]}")

    # Separación estricta de idioma: Canva ES (cuando está presente)
    if batch.get("canva_es_complete"):
        canva_blob = " ".join(
            str(v) for k, v in canva_es.items()
            if isinstance(v, str) and k not in {"P1_FUENTE", "P6_CITA"}
        )
        en_hits = QA_ES_ENGLISH_STOPWORDS.findall(canva_blob)
        if len(en_hits) >= 3:
            errors.append(f"Canva ES contiene vocabulario en inglés fuera de siglas: {sorted(set(en_hits))[:4]}")
        p6_cita = str(canva_es.get("P6_CITA", ""))
        if not re.search(r"(?:PMID|NCT|ICH)", p6_cita, re.IGNORECASE):
            warnings.append("P6_CITA en Canva ES no incluye PMID/NCT/ICH explícito.")

    # Rigor metodológico mínimo: diseño + sesgos/limitaciones
    if not QA_DESIGN_TERMS.search(combined):
        warnings.append("No se detectó descripción explícita de diseño o desenlace del estudio.")
    if not QA_BIAS_TERMS.search(combined):
        errors.append("Falta análisis explícito de sesgos, confusión residual o validez externa.")

    if errors:
        status = "Bloqueado"
    elif warnings:
        status = "Con Observaciones"
    else:
        status = "Aprobado QA"

    parts = []
    if errors:
        parts.append("ERR: " + " | ".join(errors))
    if warnings:
        parts.append("WARN: " + " | ".join(warnings))
    if not parts:
        parts.append("QA OK: PMID/NCT verificado, Ground Truth íntegro, sin clichés, idiomas separados EN/ES y sesgos explicitados.")

    return {
        "status": status,
        "errors": errors,
        "warnings": warnings,
        "summary": " ; ".join(parts)[:1850],
    }


def cmd_fetch_approved(args: argparse.Namespace) -> None:
    pages: list[dict[str, Any]] = []
    if args.page_id:
        pages = [notion_request("GET", f"/pages/{args.page_id}")]
    elif args.lote_id:
        q = notion_request(
            "POST",
            f"/databases/{EDITORIAL_DB_ID}/query",
            {"filter": {"property": "ID_Lote", "title": {"equals": args.lote_id}}},
        )
        pages = q.get("results", [])
    else:
        q = notion_request(
            "POST",
            f"/databases/{EDITORIAL_DB_ID}/query",
            {"filter": {"property": "Estado_Aprobacion", "select": {"equals": "Copy Aprobado"}}},
        )
        pages = q.get("results", [])

    if not pages:
        raise RuntimeError("No se encontraron lotes en Notion DB 2 que coincidan con el filtro.")

    batches = [parse_batch_page(pg) for pg in pages]
    if not getattr(args, "skip_qa", False):
        for b in batches:
            qa = run_scientific_qa(b)
            b["qa"] = qa
            if qa["status"] == "Bloqueado":
                raise RuntimeError(f"QA científico bloqueó lote {b['id_lote']}: {qa['summary']}")

    out_obj = {
        "editorial_db_id": EDITORIAL_DB_ID,
        "slides_template_id": SLIDES_TEMPLATE_ID,
        "canva_ig_master_id": CANVA_IG_MASTER_ID,
        "batches": batches,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(out_obj, fh, indent=2, ensure_ascii=False)
    print(f"OK fetch-approved -> {args.output} ({len(batches)} lote(s))")


def select_batch(manifest: dict[str, Any], lote_id: str | None) -> tuple[int, dict[str, Any]]:
    batches = manifest.get("batches", [])
    if not batches:
        raise RuntimeError("El manifiesto no contiene lotes.")
    if lote_id:
        for idx, b in enumerate(batches):
            if b.get("id_lote") == lote_id or b.get("page_id") == lote_id:
                return idx, b
        raise RuntimeError(f"Lote no encontrado en manifiesto: {lote_id}")
    return 0, batches[0]


def scan_leftover_placeholders(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, dict):
        for v in obj.values():
            found.extend(scan_leftover_placeholders(v))
    elif isinstance(obj, list):
        for v in obj:
            found.extend(scan_leftover_placeholders(v))
    elif isinstance(obj, str):
        found.extend(re.findall(r"\{\{[A-Z0-9_]+\}\}", obj))
    return sorted(set(found))


def run_cli(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Comando falló ({' '.join(cmd)}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def cmd_render_slides(args: argparse.Namespace) -> None:
    manifest = json.load(open(args.manifest, "r", encoding="utf-8"))
    idx, batch = select_batch(manifest, args.lote_id)
    lote = batch["id_lote"]
    slides_en = batch["slides_en"]

    safe_lote = re.sub(r"[^A-Za-z0-9._-]+", "_", lote)
    copy_title = f"Carrusel_LinkedIn_EN_{safe_lote}_EDITABLE"
    copy_raw = run_cli(
        ["gslides", "mutate", "copy", args.template_id, copy_title, "--folder", args.archive_folder, "--json"]
    )
    copy_id = None
    try:
        copy_data = json.loads(copy_raw)
        copy_id = copy_data.get("presentationId") or copy_data.get("id")
    except Exception:
        m = re.search(r"ID:\s*([A-Za-z0-9_-]{20,})", copy_raw) or re.search(r"([A-Za-z0-9_-]{30,})", copy_raw)
        if m:
            copy_id = m.group(1)
    if not copy_id:
        raise RuntimeError(f"Respuesta inesperada de gslides copy: {copy_raw}")

    ops = [
        {"op": "replace-all-text", "contains": f"{{{{{key}}}}}", "replace_text": slides_en[key]}
        for key, _ in SLIDES_EN_KEYS
    ]
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(ops, tf, indent=2, ensure_ascii=False)
        ops_path = tf.name
    try:
        run_cli(["gslides", "mutate", "batch", copy_id, "-f", ops_path, "--json"])
    finally:
        if os.path.exists(ops_path):
            os.remove(ops_path)

    verify_raw = run_cli(["gslides", "readonly", "read", copy_id, "--json"])
    leftovers = scan_leftover_placeholders(json.loads(verify_raw))
    if leftovers:
        raise RuntimeError(f"Quedaron placeholders sin reemplazar en Google Slides ({copy_id}): {leftovers}")

    pdf_path = os.path.join(tempfile.gettempdir(), f"Carrusel_LinkedIn_EN_{safe_lote}.pdf")
    run_cli(["gdrive", "readonly", "export", copy_id, pdf_path, "--format", "pdf"])
    if not os.path.exists(pdf_path) or os.path.getsize(pdf_path) < 10000:
        raise RuntimeError(f"PDF exportado inválido: {pdf_path}")
    with open(pdf_path, "rb") as fh:
        if not fh.read(5).startswith(b"%PDF-"):
            raise RuntimeError("El archivo exportado de Slides no tiene cabecera PDF válida.")

    up_raw = run_cli(
        ["gdrive", "mutate", "upload", pdf_path, "--parent", args.deliverables_folder, "--json"]
    )
    try:
        pdf_id = json.loads(up_raw)["id"]
    except Exception:
        m = re.search(r"ID:\s*([A-Za-z0-9_-]{20,})", up_raw) or re.search(r"([A-Za-z0-9_-]{30,})", up_raw)
        if not m:
            raise RuntimeError(f"Respuesta inesperada de gdrive upload: {up_raw}")
        pdf_id = m.group(1)
    pdf_url = f"https://drive.google.com/file/d/{pdf_id}/view"

    batch["linkedin_slides_copy_id"] = copy_id
    batch["linkedin_pdf_id"] = pdf_id
    batch["linkedin_pdf_url"] = pdf_url
    manifest["batches"][idx] = batch

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, ensure_ascii=False)
    print(f"OK render-slides -> copy={copy_id}, pdf_id={pdf_id}, manifest={args.output}")


def el_text(el: dict[str, Any]) -> str:
    return "".join(r.get("characters", "") for r in el.get("textRegions", []))


def el_color(el: dict[str, Any]) -> str:
    regs = el.get("textRegions", [])
    if not regs:
        return ""
    return (regs[0].get("formatting", {}).get("color") or "").lower()


def shape_color(el: dict[str, Any]) -> str:
    paths = el.get("paths", [])
    if not paths:
        return ""
    return (paths[0].get("fill", {}).get("color", {}).get("color") or "").lower()


def check_loc(lid: str) -> str:
    if not LOCATOR_RE.match(lid or ""):
        raise RuntimeError(f"locator_id inválido para Canva edit-design: {lid!r}")
    return lid


def clean_val(val: str) -> str:
    s = sanitize_single_line(val)
    if "\\n" in s or "\n" in s:
        raise RuntimeError(f"Se detectó salto de línea ilegal en texto Canva: {s!r}")
    return s


def cmd_build_canva_ops(args: argparse.Namespace) -> None:
    manifest = json.load(open(args.manifest, "r", encoding="utf-8"))
    _, batch = select_batch(manifest, args.lote_id)
    if not batch.get("canva_es_complete"):
        raise RuntimeError(
            f"canva_es incompleto para {batch.get('id_lote')}: faltan {batch.get('canva_es_missing_keys')}"
        )
    c = batch["canva_es"]

    read_data = json.load(open(args.canva_read_json, "r", encoding="utf-8"))
    tx_id = read_data.get("transaction", {}).get("transaction_id")
    dc = read_data.get("design_content")
    if isinstance(dc, str):
        dc = json.loads(dc)
    if not isinstance(dc, dict):
        raise RuntimeError("canva-read-json no contiene design_content válido.")
    doc = dc.get("document", dc)
    pages = doc.get("pages", [])
    if len(pages) != 6:
        raise RuntimeError(f"La plantilla maestra Canva debe tener 6 páginas; se encontraron {len(pages)}.")

    def content_texts(page: dict[str, Any], exclude_footer_num: bool = True) -> list[dict[str, Any]]:
        out = []
        for el in page.get("elements", []):
            if el.get("type") != "text":
                continue
            top = float(el.get("top", 0))
            left = float(el.get("left", 0))
            txt = el_text(el).strip()
            # Excluir header superior ("RWE & CLINICAL PRACTICE // ...")
            if top < 80:
                continue
            # Excluir numeración 02/06 .. 06/06 abajo a la derecha
            if exclude_footer_num and top > 1200 and left > 850:
                continue
            out.append(el)
        out.sort(key=lambda e: float(e.get("top", 0)))
        return out

    ops_pages: list[dict[str, Any]] = []

    # --- PAGE 1 ---
    p1_texts = content_texts(pages[0], exclude_footer_num=False)
    if len(p1_texts) != 4:
        raise RuntimeError(f"Página 1 esperada con 4 cajas de contenido, halladas {len(p1_texts)}")
    p1_blue, p1_white, p1_sub, p1_src = p1_texts
    white_txt = clean_val(c["P1_TITULO_BLANCO"])
    white_fs = 100 if len(white_txt) > 45 else (112 if len(white_txt) > 28 else 124)
    ops_pages.append({
        "page_index": 1,
        "page_id": pages[0].get("id") or pages[0].get("locator_id"),
        "operations": [
            {"type": "update_title", "title": clean_val(c["CANVA_TITULO"])},
            {"type": "replace_text", "locator_id": check_loc(p1_blue["locator_id"]), "text": clean_val(c["P1_TITULO_AZUL"])},
            {"type": "replace_text", "locator_id": check_loc(p1_white["locator_id"]), "text": white_txt},
            {"type": "format_text", "locator_id": check_loc(p1_white["locator_id"]), "formatting": {"font_size": white_fs}},
            {"type": "replace_text", "locator_id": check_loc(p1_sub["locator_id"]), "text": clean_val(c["P1_SUBTITULO"])},
            {"type": "replace_text", "locator_id": check_loc(p1_src["locator_id"]), "text": clean_val(c["P1_FUENTE"])},
            {"type": "resize_element", "locator_id": check_loc(p1_src["locator_id"]), "width": 680},
        ],
    })

    # --- PAGE 2 ---
    p2_texts = content_texts(pages[1])
    if len(p2_texts) != 4:
        raise RuntimeError(f"Página 2 esperada con 4 cajas de contenido, halladas {len(p2_texts)}")
    p2_h1, p2_h2, p2_b1, p2_b2 = p2_texts
    p2_h2_txt = clean_val(c["P2_TITULO_AZUL"])
    p2_h2_fs = 96 if len(p2_h2_txt) > 14 else 110
    ops_pages.append({
        "page_index": 2,
        "page_id": pages[1].get("id") or pages[1].get("locator_id"),
        "operations": [
            {"type": "replace_text", "locator_id": check_loc(p2_h1["locator_id"]), "text": clean_val(c["P2_TITULO_OSCURO"])},
            {"type": "replace_text", "locator_id": check_loc(p2_h2["locator_id"]), "text": p2_h2_txt},
            {"type": "format_text", "locator_id": check_loc(p2_h2["locator_id"]), "formatting": {"font_size": p2_h2_fs}},
            {"type": "resize_element", "locator_id": check_loc(p2_h2["locator_id"]), "width": 950},
            {"type": "replace_text", "locator_id": check_loc(p2_b1["locator_id"]), "text": clean_val(c["P2_BULLET_1"])},
            {"type": "replace_text", "locator_id": check_loc(p2_b2["locator_id"]), "text": clean_val(c["P2_BULLET_2"])},
        ],
    })

    # --- PAGE 3 ---
    p3_texts = content_texts(pages[2])
    if len(p3_texts) != 5:
        raise RuntimeError(f"Página 3 esperada con 5 cajas de contenido, halladas {len(p3_texts)}")
    p3_h1, p3_h2, p3_b1, p3_b2, p3_b3 = p3_texts
    p3_h2_txt = clean_val(c["P3_TITULO_OSCURO"])
    p3_h2_fs = 108 if len(p3_h2_txt) > 20 else 120
    ops_pages.append({
        "page_index": 3,
        "page_id": pages[2].get("id") or pages[2].get("locator_id"),
        "operations": [
            {"type": "replace_text", "locator_id": check_loc(p3_h1["locator_id"]), "text": clean_val(c["P3_TITULO_AZUL"])},
            {"type": "replace_text", "locator_id": check_loc(p3_h2["locator_id"]), "text": p3_h2_txt},
            {"type": "format_text", "locator_id": check_loc(p3_h2["locator_id"]), "formatting": {"font_size": p3_h2_fs}},
            {"type": "replace_text", "locator_id": check_loc(p3_b1["locator_id"]), "text": clean_val(c["P3_BULLET_1"])},
            {"type": "resize_element", "locator_id": check_loc(p3_b1["locator_id"]), "width": 885},
            {"type": "replace_text", "locator_id": check_loc(p3_b2["locator_id"]), "text": clean_val(c["P3_BULLET_2"])},
            {"type": "replace_text", "locator_id": check_loc(p3_b3["locator_id"]), "text": clean_val(c["P3_BULLET_3"])},
            {"type": "resize_element", "locator_id": check_loc(p3_b3["locator_id"]), "width": 885},
        ],
    })

    # --- PAGE 4 (Textos + Barras Proporcionales Dinámicas) ---
    p4_texts = content_texts(pages[3])
    if len(p4_texts) != 4:
        raise RuntimeError(f"Página 4 esperada con 4 cajas de contenido, halladas {len(p4_texts)}")
    p4_h, p4_b1, p4_b2, p4_b3 = p4_texts
    p4_h_txt = clean_val(c["P4_TITULO"])
    p4_h_fs = 96 if len(p4_h_txt) > 28 else 104

    p4_shapes = [el for el in pages[3].get("elements", []) if el.get("type") == "shape"]
    tracks = sorted([s for s in p4_shapes if shape_color(s) == "#e2e8f0"], key=lambda e: float(e.get("top", 0)))
    fill1_cands = [s for s in p4_shapes if shape_color(s) == "#0e76d1"]
    fill2_cands = [s for s in p4_shapes if shape_color(s) == "#0b172a"]
    if len(tracks) != 2 or len(fill1_cands) != 1 or len(fill2_cands) != 1:
        raise RuntimeError(
            f"Barras de Página 4 no coinciden con la Plantilla Maestra: tracks={len(tracks)}, f1={len(fill1_cands)}, f2={len(fill2_cands)}"
        )
    track1, track2 = tracks
    fill1, fill2 = fill1_cands[0], fill2_cands[0]

    p4_ops: list[dict[str, Any]] = [
        {"type": "replace_text", "locator_id": check_loc(p4_h["locator_id"]), "text": p4_h_txt},
        {"type": "format_text", "locator_id": check_loc(p4_h["locator_id"]), "formatting": {"color": "#10143b", "font_size": p4_h_fs}},
        {"type": "replace_text", "locator_id": check_loc(p4_b1["locator_id"]), "text": clean_val(c["P4_BULLET_1"])},
        {"type": "resize_element", "locator_id": check_loc(p4_b1["locator_id"]), "width": 865},
        {"type": "replace_text", "locator_id": check_loc(p4_b2["locator_id"]), "text": clean_val(c["P4_BULLET_2"])},
        {"type": "resize_element", "locator_id": check_loc(p4_b2["locator_id"]), "width": 865},
        {"type": "replace_text", "locator_id": check_loc(p4_b3["locator_id"]), "text": clean_val(c["P4_BULLET_3"])},
        {"type": "resize_element", "locator_id": check_loc(p4_b3["locator_id"]), "width": 865},
    ]

    pct1 = c.get("P4_BARRA_1_PCT")
    pct2 = c.get("P4_BARRA_2_PCT")
    if pct1 is not None and pct2 is not None:
        w1 = max(40, min(820, round(820 * float(pct1) / 100.0)))
        w2 = max(40, min(820, round(820 * float(pct2) / 100.0)))
        p4_ops.append({"type": "resize_element", "locator_id": check_loc(fill1["locator_id"]), "width": w1, "height": 20, "preserve_aspect_ratio": False})
        p4_ops.append({"type": "resize_element", "locator_id": check_loc(fill2["locator_id"]), "width": w2, "height": 20, "preserve_aspect_ratio": False})
    else:
        for bar_el in (fill1, track1, fill2, track2):
            p4_ops.append({"type": "delete_element", "locator_id": check_loc(bar_el["locator_id"])})

    ops_pages.append({
        "page_index": 4,
        "page_id": pages[3].get("id") or pages[3].get("locator_id"),
        "operations": p4_ops,
    })

    # --- PAGE 5 ---
    p5_texts = content_texts(pages[4])
    if len(p5_texts) != 4:
        raise RuntimeError(f"Página 5 esperada con 4 cajas de contenido, halladas {len(p5_texts)}")
    p5_h1, p5_h2, p5_b1, p5_b2 = p5_texts
    ops_pages.append({
        "page_index": 5,
        "page_id": pages[4].get("id") or pages[4].get("locator_id"),
        "operations": [
            {"type": "replace_text", "locator_id": check_loc(p5_h1["locator_id"]), "text": clean_val(c["P5_TITULO_OSCURO"])},
            {"type": "replace_text", "locator_id": check_loc(p5_h2["locator_id"]), "text": clean_val(c["P5_TITULO_AZUL"])},
            {"type": "replace_text", "locator_id": check_loc(p5_b1["locator_id"]), "text": clean_val(c["P5_BULLET_1"])},
            {"type": "resize_element", "locator_id": check_loc(p5_b1["locator_id"]), "width": 840},
            {"type": "replace_text", "locator_id": check_loc(p5_b2["locator_id"]), "text": clean_val(c["P5_BULLET_2"])},
            {"type": "resize_element", "locator_id": check_loc(p5_b2["locator_id"]), "width": 840},
        ],
    })

    # --- PAGE 6 ---
    p6_texts = content_texts(pages[5])
    if len(p6_texts) != 5:
        raise RuntimeError(f"Página 6 esperada con 5 cajas de contenido, halladas {len(p6_texts)}")
    p6_h1, p6_h2, p6_b1, p6_b2, p6_cita = p6_texts
    ops_pages.append({
        "page_index": 6,
        "page_id": pages[5].get("id") or pages[5].get("locator_id"),
        "operations": [
            {"type": "replace_text", "locator_id": check_loc(p6_h1["locator_id"]), "text": clean_val(c["P6_TITULO_OSCURO"])},
            {"type": "replace_text", "locator_id": check_loc(p6_h2["locator_id"]), "text": clean_val(c["P6_TITULO_AZUL"])},
            {"type": "replace_text", "locator_id": check_loc(p6_b1["locator_id"]), "text": clean_val(c["P6_BULLET_1"])},
            {"type": "resize_element", "locator_id": check_loc(p6_b1["locator_id"]), "width": 840},
            {"type": "replace_text", "locator_id": check_loc(p6_b2["locator_id"]), "text": clean_val(c["P6_BULLET_2"])},
            {"type": "resize_element", "locator_id": check_loc(p6_b2["locator_id"]), "width": 840},
            {"type": "resize_element", "locator_id": check_loc(p6_cita["locator_id"]), "width": 720},
            {"type": "replace_text", "locator_id": check_loc(p6_cita["locator_id"]), "text": clean_val(c["P6_CITA"])},
        ],
    })

    out_obj = {
        "id_lote": batch["id_lote"],
        "design_id": read_data.get("design_metadata", {}).get("id"),
        "transaction_id": tx_id,
        "pages": ops_pages,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(out_obj, fh, indent=2, ensure_ascii=False)
    print(f"OK build-canva-ops -> {args.output} (6 páginas, barras={'ON' if pct1 is not None and pct2 is not None else 'DELETED'})")


def cmd_upload_canva_pdf(args: argparse.Namespace) -> None:
    manifest = json.load(open(args.manifest, "r", encoding="utf-8"))
    idx, batch = select_batch(manifest, args.lote_id)
    pdf_path = args.pdf_path
    if not os.path.exists(pdf_path) or os.path.getsize(pdf_path) < 10000:
        raise RuntimeError(f"Archivo PDF inválido: {pdf_path}")
    with open(pdf_path, "rb") as fh:
        if not fh.read(5).startswith(b"%PDF-"):
            raise RuntimeError(f"El archivo no tiene cabecera PDF válida: {pdf_path}")

    up_raw = run_cli(
        ["gdrive", "mutate", "upload", pdf_path, "--parent", args.deliverables_folder, "--json"]
    )
    up_data = json.loads(up_raw)
    pdf_id = up_data["id"]
    pdf_url = f"https://drive.google.com/file/d/{pdf_id}/view"

    batch["ig_pdf_id"] = pdf_id
    batch["ig_pdf_url"] = pdf_url
    if args.canva_edit_url:
        batch["ig_canva_url"] = args.canva_edit_url
    if args.canva_design_id:
        batch["ig_canva_design_id"] = args.canva_design_id
    manifest["batches"][idx] = batch

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, ensure_ascii=False)
    print(f"OK upload-canva-pdf -> ig_pdf_id={pdf_id}, manifest={args.output}")



def cmd_sync_notion(args: argparse.Namespace) -> None:
    manifest = json.load(open(args.manifest, "r", encoding="utf-8"))
    _, batch = select_batch(manifest, args.lote_id)
    page_id = batch["page_id"]

    props: dict[str, Any] = {
        "Estado_Aprobacion": {"select": {"name": args.estado}},
    }
    li_url = args.linkedin_pdf_url or batch.get("linkedin_pdf_url")
    ig_canva = args.canva_edit_url or batch.get("ig_canva_url")
    ig_pdf = args.ig_pdf_url or batch.get("ig_pdf_url")

    if li_url:
        props["URL_PDF_Carrusel"] = {"url": li_url}
    if ig_canva:
        props["URL_Canva_IG"] = {"url": ig_canva}
    if ig_pdf:
        props["URL_PDF_IG"] = {"url": ig_pdf}

    qa_res = batch.get("qa") or run_scientific_qa(batch)
    props["QA_Cientifico"] = {"select": {"name": qa_res["status"]}}
    props["QA_Detalle"] = {"rich_text": [{"type": "text", "text": {"content": qa_res["summary"][:1900]}}]}

    nota = args.nota or f"Dual OK — LinkedIn Slides (EN) + Instagram Canva (ES) generados para {batch['id_lote']}."
    props["Notas_Revision"] = {"rich_text": [{"type": "text", "text": {"content": nota[:1900]}}]}

    notion_request("PATCH", f"/pages/{page_id}", {"properties": props})
    print(f"OK sync-notion -> page_id={page_id}, estado={args.estado}, qa={qa_res['status']}")

    if not args.skip_portfolio:
        cmd_sync_portfolio(Path(__file__).resolve().parents[2])


def cmd_qa_check(args: argparse.Namespace) -> None:
    batches: list[dict[str, Any]] = []
    if args.manifest:
        manifest = json.load(open(args.manifest, "r", encoding="utf-8"))
        batches = manifest.get("batches", [])
        if args.lote_id:
            _, b = select_batch(manifest, args.lote_id)
            batches = [b]
    else:
        if args.lote_id:
            q = notion_request(
                "POST",
                f"/databases/{EDITORIAL_DB_ID}/query",
                {"filter": {"property": "ID_Lote", "title": {"equals": args.lote_id}}},
            )
            pages = q.get("results", [])
        else:
            q = notion_request("POST", f"/databases/{EDITORIAL_DB_ID}/query", {"page_size": 50})
            pages = q.get("results", [])
        for pg in pages:
            try:
                batches.append(parse_batch_page(pg))
            except Exception as exc:
                id_lote = get_page_prop_text(pg.get("properties", {}).get("ID_Lote", {})) or pg["id"]
                batches.append({"page_id": pg["id"], "id_lote": id_lote, "parse_error": str(exc)})

    report: list[dict[str, Any]] = []
    blocked = 0
    for b in batches:
        if "parse_error" in b:
            qa = {"status": "Bloqueado", "errors": [b["parse_error"]], "warnings": [], "summary": f"ERR: {b['parse_error']}"}
        else:
            qa = run_scientific_qa(b)
        if qa["status"] == "Bloqueado":
            blocked += 1
        if args.update_notion and b.get("page_id"):
            notion_request(
                "PATCH",
                f"/pages/{b['page_id']}",
                {
                    "properties": {
                        "QA_Cientifico": {"select": {"name": qa["status"]}},
                        "QA_Detalle": {"rich_text": [{"type": "text", "text": {"content": qa["summary"][:1900]}}]},
                    }
                },
            )
        entry = {"id_lote": b.get("id_lote"), "page_id": b.get("page_id"), **qa}
        report.append(entry)
        print(f"[{qa['status']}] {entry['id_lote']}: {qa['summary']}")

    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, ensure_ascii=False)
    if args.strict and blocked > 0:
        raise RuntimeError(f"qa-check en modo estricto: {blocked} lote(s) bloqueado(s).")



OUTBOUND_FORBIDDEN_PATTERNS = [
    (r"\b(cero|zero|anti)[\s-]*phi\b", "Uso prohibido de 'Cero/Zero/Anti-PHI' en copy externo."),
    (r"\btarifas?\s+exactas?\b", "Usar 'Tarifas de referencia en USD', nunca 'Tarifas exactas'."),
    (r"\b600\+", "Prohibido sumar 400+ y 200+ en '600+'."),
    (r"\bhilo\s+salud\b", "Prohibido mencionar 'Hilo Salud'."),
    (r"pendiente:\s*revisi[oó]n\s+jur[ií]dica", "Etiqueta obsoleta de revisión jurídica pendiente."),
    (r"00_ground_truth_cv\.md|notion\s*db\s*\d|03_playbook_outbound", "Exposición de archivo/base interna."),
    (r"canva\.com|drive\.google\.com/drive/folders", "Exposición de enlace Canva o carpeta privada de Drive."),
    (r"\b(1[.,]200|1[.,]400|3[.,]960|5[.,]280|105\s*[-–]\s*110|75%\s*enrollment)\b", "Posible cifra SSO estimada no verificada."),
    (r"\btiktok\b", "TikTok está excluido de la estrategia."),
    (r"\bblindada\b", "Historia Clínica Blindada fue retirada del frente comercial."),
    (r"\bdemo-sint\b", "DEMO-SINT retirado del frente comercial."),
]


def cmd_outbound_qa(args: argparse.Namespace) -> None:
    body = ""
    if args.body_file:
        body = Path(args.body_file).read_text(encoding="utf-8")
    elif args.body:
        body = args.body
    else:
        raise SystemExit("ERROR: proporcionar --body-file o --body.")

    subject = args.subject or ""
    combined = f"{subject}\n{body}"
    errors: list[str] = []
    warnings: list[str] = []

    for pat, msg in OUTBOUND_FORBIDDEN_PATTERNS:
        if re.search(pat, combined, flags=re.IGNORECASE):
            errors.append(f"[BLOCK] {msg}")

    if not re.search(r'\b(responde\s+"?no"?|reply\s+"?no"?)\b', body, flags=re.IGNORECASE):
        warnings.append("[WARN] No se detectó línea explícita de opt-out ('responde \"no\"' / 'reply \"no\"').")

    if re.search(r"\bich[\s-]?gcp\b", combined, flags=re.IGNORECASE) and re.search(
        r"(certificado|certified|aprobado|completado|completed)", combined, flags=re.IGNORECASE
    ):
        errors.append("[BLOCK] No dar ICH-GCP por aprobado/completado (sigue en curso).")

    if args.email and args.check_db3:
        target = args.email.strip().lower()
        res = notion_request("POST", f"/databases/{CRM_DB_ID}/query", {"page_size": 100})
        for row in res.get("results", []):
            em = get_page_prop_text(row.get("properties", {}).get("Correo", {})).strip().lower()
            if em and em == target:
                emp = get_page_prop_text(row.get("properties", {}).get("Empresa", {}))
                est = get_page_prop_text(row.get("properties", {}).get("Estado", {}))
                errors.append(f"[BLOCK] Correo duplicado en Notion DB3: {emp} (Estado={est}).")
                break
        job_norms, _ = _existing_job_companies()
        job_domains = _existing_job_domains()
        if _is_job_conflict(target.split("@")[-1], target, job_norms, job_domains):
            errors.append("[BLOCK] Dominio/empresa reservada para Empleabilidad (prohibido outbound B2B Pulso RWE).")

    if args.source_url and args.email:
        if "pubmed.ncbi.nlm.nih.gov" in args.source_url.lower():
            warnings.append("[WARN] Evitar pubmed.ncbi.nlm.nih.gov como URL_Fuente_Correo (oculta emails en HTML).")
        try:
            req = urllib.request.Request(args.source_url, headers={"User-Agent": "Mozilla/5.0 PulsoRWE-QA/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                status = getattr(resp, "status", 200)
                html_txt = resp.read().decode("utf-8", errors="ignore")
                if status != 200:
                    errors.append(f"[BLOCK] URL_Fuente_Correo devolvió HTTP {status}.")
                elif args.email.strip().lower() not in html_txt.lower():
                    errors.append("[BLOCK] El correo literal no aparece en el HTML de URL_Fuente_Correo.")
        except Exception as exc:
            errors.append(f"[BLOCK] No se pudo verificar URL_Fuente_Correo: {exc}")

    for e in errors:
        print(e)
    for w in warnings:
        print(w)

    if errors:
        print(f"FAIL outbound-qa ({len(errors)} bloqueos, {len(warnings)} advertencias)")
        raise SystemExit(2)
    print(f"OK outbound-qa (0 bloqueos, {len(warnings)} advertencias)")


def cmd_draft_from_validated(args: argparse.Namespace) -> None:
    ed_res = notion_request("POST", f"/databases/{EDITORIAL_DB_ID}/query", {"page_size": 100})
    existing_ids: set[str] = set()
    for row in ed_res.get("results", []):
        fid = get_page_prop_text(row.get("properties", {}).get("Fuente_ID", {})).strip().upper()
        if fid:
            existing_ids.add(fid)

    tm_res = notion_request(
        "POST",
        f"/databases/{BANCO_TEMAS_DB_ID}/query",
        {"page_size": 100, "filter": {"property": "Estado", "select": {"equals": "Validado"}}},
    )
    rows = tm_res.get("results", [])
    candidates: list[dict[str, str]] = []
    for row in rows:
        p = row.get("properties", {})
        fid = get_page_prop_text(p.get("Fuente_ID", {})).strip()
        if not fid or fid.upper() in existing_ids:
            continue
        title = ""
        for k, v in p.items():
            if v.get("type") == "title":
                title = get_page_prop_text(v)
                break
        furl = get_page_prop_text(p.get("Fuente_URL", {}))
        area = get_page_prop_text(p.get("Area_Terapeutica", {})) or "Pharma RWE / Medical Affairs"
        candidates.append({"page_id": row["id"], "fuente_id": fid, "title": title, "fuente_url": furl, "area": area})

    selected = candidates[: max(0, args.limit)]
    today_s = date.today().isoformat()
    created = 0
    for c in selected:
        safe_fid = re.sub(r"[^A-Za-z0-9]", "", c["fuente_id"])[:24]
        lote_id = f"{today_s}_lote_{safe_fid}"
        src_skill = "clinical-trials-database" if c["fuente_id"].upper().startswith("NCT") else "pubmed-database + literature-search-europepmc"
        if not args.allow_skeleton or args.dry_run:
            print(f"[READY_FOR_DRAFT] {lote_id} | {c['fuente_id']} | skill={src_skill} | {c['title'][:75]}")
            continue
        payload = {
            "parent": {"database_id": EDITORIAL_DB_ID},
            "properties": {
                "ID_Lote": {"title": [{"text": {"content": lote_id}}]},
                "Fuente_ID": {"rich_text": [{"text": {"content": c["fuente_id"]}}]},
                "Fuente_URL": {"url": c["fuente_url"] or None},
                "Estado_Aprobacion": {"select": {"name": "Por Aprobar"}},
                "Linea_Contenido": {"select": {"name": "Pharma RWE / Medical Affairs"}},
                "Canal": {"multi_select": [{"name": "LinkedIn"}, {"name": "X"}, {"name": "Instagram"}]},
                "Notas_Revision": {
                    "rich_text": [{"text": {"content": f"Esqueleto manual desde Banco de Temas ({c['title'][:120]})."}}]
                },
            },
        }
        notion_request("POST", "/pages", payload)
        created += 1
        print(f"CREATED {lote_id} ({c['fuente_id']}) -> DB2 Por Aprobar")

    print(
        f"OK draft-from-validated -> {len(candidates)} elegibles, {len(selected)} seleccionados, "
        f"{created} creados (allow_skeleton={args.allow_skeleton}, dry_run={args.dry_run})."
    )





# =====================================================================
# REVENUE AUTOMATION, EDITORIAL PRUNING & JOB RADAR (2026-12-26 UPGRADE)
# =====================================================================

def _business_days_between(d0: date, d1: date) -> int:
    if d1 <= d0:
        return 0
    days = 0
    cur = d0
    while cur < d1:
        cur = date.fromordinal(cur.toordinal() + 1)
        if cur.weekday() < 5:
            days += 1
    return days


def _parse_draft_id(raw: str) -> str:
    try:
        dobj = json.loads(raw)
        return str(dobj.get("id") or dobj.get("draftId") or dobj.get("draft", {}).get("id") or "")
    except Exception:
        m = re.search(r"\b(r-?[0-9]+)\b", raw) or re.search(r"ID:\s*([A-Za-z0-9_-]+)", raw)
        return m.group(1) if m else ""


def _run_gmail_cli(args_list: list[str]) -> str:
    proc = subprocess.run(["gmail"] + args_list, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"gmail CLI failed ({' '.join(args_list)}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def _check_outbound_text(subject: str, body: str) -> list[str]:
    combined = f"{subject}\n{body}"
    errs: list[str] = []
    for pat, msg in OUTBOUND_FORBIDDEN_PATTERNS:
        if re.search(pat, combined, flags=re.IGNORECASE):
            errs.append(msg)
    if re.search(r"\bich[\s-]?gcp\b", combined, flags=re.IGNORECASE) and re.search(
        r"(certificado|certified|aprobado|completado|completed)", combined, flags=re.IGNORECASE
    ):
        errs.append("ICH-GCP no debe darse por certificado (sigue en curso).")
    return errs


def cmd_auto_promote_qa(dry_run: bool = False) -> None:
    """Elimina el cuello de botella manual: todo lote 'Por Aprobar' con QA OK + Ground Truth pasa a 'Copy Aprobado'."""
    rows = query_all_db(
        EDITORIAL_DB_ID,
        {"property": "Estado_Aprobacion", "select": {"equals": "Por Aprobar"}},
    )
    promoted = 0
    skipped = 0
    for page in rows:
        pid = page["id"]
        props = page.get("properties", {})
        lote = get_page_prop_text(props.get("ID_Lote", {})) or pid[:8]
        gt_ok = bool(props.get("Verificado_Ground_Truth", {}).get("checkbox"))
        batch = parse_batch_page(page)
        qa = run_scientific_qa(batch)
        if gt_ok and qa["status"] == "Aprobado QA":
            if not dry_run:
                notion_request(
                    "PATCH",
                    f"/pages/{pid}",
                    {
                        "properties": {
                            "Estado_Aprobacion": {"select": {"name": "Copy Aprobado"}},
                            "QA_Cientifico": {"select": {"name": qa["status"]}},
                            "QA_Detalle": {"rich_text": [{"type": "text", "text": {"content": qa["summary"][:1900]}}]},
                            "Notas_Revision": {
                                "rich_text": [
                                    {
                                        "type": "text",
                                        "text": {
                                            "content": f"Auto-promovido a Copy Aprobado ({date.today().isoformat()}): QA OK + Verificado Ground Truth. Prioridad LinkedIn EN."
                                        },
                                    }
                                ]
                            },
                        }
                    },
                )
            print(f"  PROMOTED -> {lote} ({batch.get('fuente_id')})")
            promoted += 1
        else:
            print(f"  SKIP -> {lote} | gt_ok={gt_ok} | qa={qa['status']} | {qa['summary'][:120]}")
            skipped += 1
    print(f"OK auto-promote-qa: {promoted} promovidos, {skipped} retenidos (dry_run={dry_run}).")


def _extract_commercial_emails_from_xml(xml_text: str) -> list[tuple[str, str]]:
    """Extrae pares (email, afiliación) desde XML full-text Europe PMC o HTML."""
    results: list[tuple[str, str]] = []
    seen: set[str] = set()
    # Primero intentar pares <aff> / <corresp>
    for m in re.finditer(r"<(?:corresp|aff|contrib)[^>]*>([\s\S]{0,600}?)</(?:corresp|aff|contrib)>", xml_text, re.IGNORECASE):
        chunk = re.sub(r"<[^>]+>", " ", m.group(1))
        chunk = re.sub(r"\s+", " ", chunk).strip()
        for em in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,12}", chunk):
            eml = em.lower().strip(".,;)")
            if eml not in seen:
                seen.add(eml)
                results.append((eml, chunk[:300]))
    if not results:
        for em in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,12}", xml_text):
            eml = em.lower().strip(".,;)")
            if eml not in seen:
                seen.add(eml)
                results.append((eml, ""))
    return results


ACADEMIC_DOMAIN_RE = re.compile(
    r"(?:\.edu$|\.edu\.|\.ac\.[a-z]{2}$|\.gov$|\.gov\.|\.org$|\.nhs\.uk$|\.nih\.gov$|\.who\.int$|"
    r"gmail\.com$|yahoo\.com$|hotmail\.com$|outlook\.com$|icloud\.com$|live\.com$|proton\.me$|"
    r"university|univ\.|hospital|clinic|med\.|healthsystem|kaiser|mayo\.edu|stanford|harvard|"
    r"ucsf|jhmi|mgh|bwh|clevelandclinic|inserm|cnrs|mpg\.de|eth\.ch|karolinska|ki\.se|"
    r"unimelb|utoronto|ubc\.ca|mcgill|ox\.ac|cam\.ac|imperial\.ac|ucl\.ac|kcl\.ac|"
    r"springer|elsevier|wiley|nature\.com|bmj\.com|thelancet|mdpi\.com|frontiersin|plos\.org|"
    r"jmir\.org|sagepub|tandfonline|oup\.com|nih\.gov|cdc\.gov|fda\.gov|ema\.europa|chmp)",
    re.IGNORECASE,
)

# Dominios conocidos de agencias MedComms, RWE consultancies y HealthTech globales (USD/EUR/GBP)
COMMERCIAL_VERTICAL_KEYWORDS = {
    "MEDCOMMS": [
        "medical communications", "medcomms", "scientific communications", "real world evidence",
        "real-world evidence", "adelphi", "costello", "open health", "envision pharma", "evidera",
        "iqvia", "cytel", "avalere", "trinity life", "clarivate", "fishawack", "avalere health",
        "prime global", "oxford pharma", "pharma genesis", "precision value", "precision aq",
        "health economics", "heor", "evidence synthesis", "medical writing", "ashfield", "syneos",
        "parexel", "iconplc", "kantar", "lumanity", "putnam", "analysisgroup", "kpmg", "mckinsey",
        "mtech access", "lcb", "rtihs", "rti health", "excerpta", "enlight", "medthink", "cactused",
        "cactuslife", "scientific consultancy", "value & access", "market access", "pharmacovigilance",
        "med affairs", "bionical", "insignia", "medcom", "healthware", "havas", "publicis", "omnicom",
        "ipg health", "mccann", "klick", "real chemistry", "w2o", "scicom", "medistrava", "scipromed",
        "nucleus global", "medical strategy", "global evidence", "karger", "medscape", "webmd",
    ],
    "HEALTHTECH": [
        "health", "therapeutics", "digital", "telehealth", "telemedicine", "biosciences", "biotech",
        "pharma", "analytics", "informatics", "genomics", "diagnostics", "ai ", "labs", "bio",
        "medical", "care", "wellness", "metabolic", "diabetes", "obesity", "weight", "cardio",
        "flatiron", "tempus", "komodo", "trinetx", "veradigm", "omada", "livongo", "teladoc",
        "calibrate", "noom", "ro.co", "found", "ww.com", "weightwatchers", "lillydirect", "dexcom",
        "abbott", "twin health", "virta", "lark", "helloheart", "dario", "vida.com", "goodrx",
        "optum", "cerner", "athena", "epic", "medidata", "veeva", "triomics", "athelas", "aetion",
        "nference", "concertai", "syapse", "picnic", "evidation", "acuity", "verily", "helix",
        "guardant", "color.com", "parsley", "maven", "springhealth", "lyra", "headway", "alma",
        "sesame", "amazon one", "onemedical", "carbon health", "plushcare", "khealth", "ada.com",
        "babylon", "kry.se", "livi", "oviva", "yazio", "lifesum", "secondnature", "numan",
        "manual.co", "medexpress", "simpleonline", "juniper", "eucalyptus", "hims", "forhers",
    ],
}

NEGATIVE_AFF_RE = re.compile(
    r"\b(?:university|college|school of medicine|department of|hospital|medical center|infirmary|"
    r"institute of|ministry of|national institutes|public health agency|va medical|veterans affairs|"
    r"clinic foundation|polyclinic|centro de investigaci|hospital universitario|universidad|"
    r"trust nhs|nhs foundation|faculty of|academic|research centre for|children's hospital)\b",
    re.IGNORECASE,
)


def _existing_crm_keys() -> tuple[set[str], set[str], set[str]]:
    emails: set[str] = set()
    domains: set[str] = set()
    names: set[str] = set()
    for row in query_all_db(CRM_DB_ID):
        p = row.get("properties", {})
        em = get_page_prop_text(p.get("Correo", {})).strip().lower()
        dom = get_page_prop_text(p.get("Dominio", {})).strip().lower()
        emp = get_page_prop_text(p.get("Empresa", {})).strip().lower()
        if em:
            emails.add(em)
            if "@" in em:
                domains.add(em.split("@", 1)[1])
        if dom:
            domains.add(dom)
        if emp:
            names.add(re.sub(r"[^a-z0-9]", "", emp))
    return emails, domains, names


EMPLOYMENT_RESERVED_PATH = Path(__file__).resolve().parent / "employment_reserved.json"


def _norm_company(raw: str) -> str:
    base = re.split(r"[—–\-|]", raw or "")[0]
    base = re.sub(r"\b(?:inc\.?|ltd\.?|llc|gmbh|ag|corp\.?|limited|plc|a/s|s\.?a\.?s\.?|s\.?a\.?|e\.?u\.?)\b", "", base, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]", "", base.lower())


def _extract_host(raw: str) -> str:
    val = (raw or "").strip().lower()
    if not val:
        return ""
    if "@" in val and "://" not in val:
        val = val.split("@", 1)[1]
    elif "://" in val:
        val = urllib.parse.urlparse(val).netloc or ""
    else:
        val = val.split("/", 1)[0]
    val = val.split(":", 1)[0].lstrip("www.").strip(".")
    return val


def _load_employment_reserved() -> tuple[set[str], set[str], list[str]]:
    """Carga lista corporativa de empresas reservadas para Empleabilidad (sin datos personales)."""
    norms: set[str] = set()
    domains: set[str] = set()
    labels: list[str] = []
    if not EMPLOYMENT_RESERVED_PATH.exists():
        return norms, domains, labels
    try:
        data = json.loads(EMPLOYMENT_RESERVED_PATH.read_text(encoding="utf-8"))
    except Exception:
        return norms, domains, labels
    for item in data.get("reserved_companies", []):
        comp = str(item.get("company") or "").strip()
        if comp:
            labels.append(comp)
            nc = _norm_company(comp)
            if nc and len(nc) >= 4:
                norms.add(nc)
        for alias in item.get("aliases", []):
            na = _norm_company(str(alias))
            if na and len(na) >= 4:
                norms.add(na)
        for dom in item.get("domains", []):
            hd = _extract_host(str(dom))
            if hd:
                domains.add(hd)
    return norms, domains, labels


def _existing_job_domains() -> set[str]:
    _, domains, _ = _load_employment_reserved()
    try:
        for row in query_all_db(CRM_DB_ID):
            p = row.get("properties", {})
            pipe = get_page_prop_text(p.get("Pipeline", {}))
            etapa = get_page_prop_text(p.get("Etapa", {}))
            if pipe == "Empleabilidad Pharma/CRO" and etapa != "Descartado":
                dom = _extract_host(get_page_prop_text(p.get("Dominio", {})))
                em = _extract_host(get_page_prop_text(p.get("Correo", {})))
                if dom:
                    domains.add(dom)
                if em:
                    domains.add(em)
    except Exception:
        pass
    return domains


def _existing_job_companies() -> tuple[set[str], list[str]]:
    """Restricción cruzada Empleabilidad vs Outbound B2B:
    Combina vacantes activas/rastreadas en Empleabilidad Pharma/CRO (Etapa != Descartado)
    con la lista corporativa reservada en employment_reserved.json."""
    norms, _, labels = _load_employment_reserved()
    try:
        for row in query_all_db(CRM_DB_ID):
            p = row.get("properties", {})
            pipe = get_page_prop_text(p.get("Pipeline", {}))
            etapa = get_page_prop_text(p.get("Etapa", {}))
            emp = get_page_prop_text(p.get("Empresa", {})).strip()
            if pipe == "Empleabilidad Pharma/CRO" and etapa != "Descartado":
                if "pipeline empleabilidad" in emp.lower():
                    continue
                nc = _norm_company(emp)
                if nc and len(nc) >= 3:
                    norms.add(nc)
                    labels.append(emp)
    except Exception:
        pass
    return norms, labels


def _is_job_conflict(
    company: str,
    email_or_domain: str,
    job_norms: set[str],
    job_domains: set[str] | None = None,
) -> bool:
    nc = _norm_company(company)
    host = _extract_host(email_or_domain)
    dom_root = re.sub(r"[^a-z0-9]", "", host.split(".")[0]) if host else ""
    if job_domains is None:
        _, job_domains, _ = _load_employment_reserved()
    if host:
        for jd in job_domains:
            if host == jd or host.endswith("." + jd):
                return True
            jd_root = re.sub(r"[^a-z0-9]", "", jd.split(".")[0])
            if len(dom_root) >= 5 and len(jd_root) >= 5 and (dom_root == jd_root):
                return True
    for jn in job_norms:
        if nc and (jn == nc or (len(jn) >= 5 and jn in nc) or (len(nc) >= 5 and nc in jn)):
            return True
        if dom_root and len(dom_root) >= 5 and len(jn) >= 5 and (jn == dom_root or jn in dom_root or dom_root in jn):
            return True
    return False


def _existing_pulso_b2b_companies() -> tuple[set[str], set[str], list[str]]:
    """Firewall inverso (Pulso RWE -> Empleo):
    Obtiene todas las empresas prospecto/activas en Consultoría Pulso RWE de Notion DB3
    para bloquear que sean postuladas o rastreadas como empleos."""
    norms: set[str] = {"fortrea", "jazzpharma"}
    domains: set[str] = {"fortrea.com", "jazzpharma.com"}
    labels: list[str] = []
    for row in query_all_db(CRM_DB_ID):
        p = row.get("properties", {})
        pipe = get_page_prop_text(p.get("Pipeline", {}))
        tipo = get_page_prop_text(p.get("Tipo_Registro", {}))
        emp = get_page_prop_text(p.get("Empresa", {})).strip()
        if tipo == "PROSPECTO" or pipe == "Consultoría Pulso RWE":
            if "pulso rwe" in emp.lower() and "oferta inicial" in emp.lower():
                continue
            if emp:
                labels.append(emp)
                nc = _norm_company(emp)
                if nc and len(nc) >= 3:
                    norms.add(nc)
            dom = _extract_host(get_page_prop_text(p.get("Dominio", {})))
            em_dom = _extract_host(get_page_prop_text(p.get("Correo", {})))
            for d in (dom, em_dom):
                if d:
                    domains.add(d)
                    d_root = re.sub(r"[^a-z0-9]", "", d.split(".")[0])
                    if len(d_root) >= 5:
                        norms.add(d_root)
    return norms, domains, labels


def _is_pulso_b2b_conflict(
    company: str,
    url_or_domain: str,
    pulso_norms: set[str],
    pulso_domains: set[str],
) -> bool:
    nc = _norm_company(company)
    host = _extract_host(url_or_domain)
    dom_root = re.sub(r"[^a-z0-9]", "", host.split(".")[0]) if host else ""
    if host:
        for pd in pulso_domains:
            if host == pd or host.endswith("." + pd):
                return True
            pd_root = re.sub(r"[^a-z0-9]", "", pd.split(".")[0])
            if len(dom_root) >= 5 and len(pd_root) >= 5 and dom_root == pd_root:
                return True
    for pn in pulso_norms:
        if nc and (pn == nc or (len(pn) >= 5 and pn in nc) or (len(nc) >= 5 and nc in pn)):
            return True
        if dom_root and len(dom_root) >= 5 and len(pn) >= 5 and (pn == dom_root or pn in dom_root or dom_root in pn):
            return True
    # Also detect company slug inside ATS URLs (e.g. boards.greenhouse.io/flatironhealth/...)
    low_url = (url_or_domain or "").lower()
    if low_url and any(ats in low_url for ats in ("greenhouse.io/", "lever.co/", "ashbyhq.com/")):
        for pn in pulso_norms:
            if len(pn) >= 5 and f"/{pn}" in low_url:
                return True
    return False


def _classify_commercial_lead(email: str, aff: str) -> tuple[str | None, str]:
    dom = email.split("@", 1)[1].lower()
    if ACADEMIC_DOMAIN_RE.search(dom):
        return None, ""
    if any(dom.endswith(sfx) for sfx in (".edu", ".gov", ".org", ".mil", ".int", ".ac.uk", ".ac.jp", ".edu.co", ".edu.mx", ".edu.ar", ".edu.br", ".edu.es")):
        return None, ""
    # Si es un dominio corporativo .com/.co.uk/.io/.ai/.health/.de/.fr/.nl/.ch/.se/.dk/.eu/.us
    blob = f"{dom} {aff}".lower()
    # Excluir si la afiliación es puramente hospital/universidad salvo que el dominio sea claramente una agencia/empresa comercial
    is_medcomms = any(k in blob for k in COMMERCIAL_VERTICAL_KEYWORDS["MEDCOMMS"])
    if is_medcomms:
        # Extraer nombre limpio de la empresa
        comp = dom.split(".")[0].replace("-", " ").title()
        return "MEDCOMMS", comp
    is_ht = any(k in blob for k in COMMERCIAL_VERTICAL_KEYWORDS["HEALTHTECH"])
    if is_ht and not NEGATIVE_AFF_RE.search(aff.split(",")[0] if aff else ""):
        comp = dom.split(".")[0].replace("-", " ").title()
        return "HEALTHTECH", comp
    # Si el email está en dominio corporativo limpio (Inc/Ltd/LLC/GmbH/AG/Health/Bio/Med) y no parece académico
    if re.search(r"\b(?:inc\.?|ltd\.?|llc|gmbh|ag|corp\.?|limited|plc|therapeutics|analytics|consulting|consultancy|communications|solutions|technologies|digital)\b", aff, re.IGNORECASE):
        if not NEGATIVE_AFF_RE.search(aff[:80]):
            comp = dom.split(".")[0].replace("-", " ").title()
            vert = "MEDCOMMS" if re.search(r"comm|writing|evidence|heor|consult|access|editorial", aff, re.IGNORECASE) else "HEALTHTECH"
            return vert, comp
    return None, ""


def _guess_company_name(aff: str, email: str) -> str:
    dom_part = email.split("@", 1)[1].split(".")[0].replace("-", " ").title()
    if aff:
        first_part = re.split(r"[,;]", aff)[0].strip()
        first_part = re.sub(r"^(?:corresponding author|correspondence:?|electronic address:?|\d+)\s*", "", first_part, flags=re.IGNORECASE).strip()
        if 3 <= len(first_part) <= 65 and not re.search(r"\b(?:dept|department|division|section|email|address|box)\b", first_part, re.IGNORECASE):
            if not re.search(r"^[a-z0-9._-]+@", first_part, re.IGNORECASE):
                return first_part
    return dom_part


def _guess_first_name(author_str: str, email: str) -> str:
    if author_str:
        parts = author_str.strip().split()
        if parts and len(parts[-1]) <= 2 and len(parts) >= 2:
            return parts[0].strip(",.")
        if parts:
            # Europe PMC fullName suele ser "John Smith"
            cand = parts[0].strip(",.")
            if len(cand) >= 3 and cand.isalpha():
                return cand.title()
    local = email.split("@", 1)[0]
    if "." in local:
        fn = local.split(".")[0]
        if len(fn) >= 3 and fn.isalpha():
            return fn.title()
    return "Team"


def _build_usd_outreach_email(lead: dict[str, Any]) -> tuple[str, str]:
    vert = lead["vertical"]
    comp = lead["company"]
    name = lead["first_name"]
    title_short = sanitize_single_line(lead["paper_title"])[:95].rstrip(".")
    year = lead["year"] or "2026"
    if vert == "MEDCOMMS":
        subject = f"physician-led evidence synthesis for {comp}"
        offer_line = "modular scientific synthesis and B2B evidence assets (reference: $185 USD per piece or $300 USD bounded P0 pilot, public sources only, no patient data)"
        cta = "Would a brief 2-page public-source cardiometabolic sample or our scope calculator be useful before your next peak delivery window?"
    else:
        subject = f"clinical criteria & variable dictionaries for {comp}"
        offer_line = "standardized inclusion/exclusion matrices, variable dictionaries, and critical evidence appraisals (reference: $625 USD S2a or $300 USD bounded P0 pilot, public sources or patient-free drafts only)"
        cta = "Would it make sense to share the link to our public work samples and interactive scope calculator so your clinical team can evaluate the output format?"

    salutation = f"{name}," if name and name != "Team" else f"{comp} team,"
    body = (
        f"{salutation}\n\n"
        f"I read {comp}'s recent {year} publication on \"{title_short}\" ({lead['journal']}).\n\n"
        f"Translating cardiometabolic and real-world evidence into reproducible study definitions or traceable executive deliverables often creates physician-review bottlenecks. "
        f"Through Pulso RWE, I provide independent MD-level support for US and European teams via {offer_line}. "
        f"You can review two verified public samples and estimate scope directly at {PORTFOLIO_URL}#calculadora\n\n"
        f"{cta}\n\n"
        f"Lucas Felipe González García, MD\n"
        f"Pulso RWE | {OUTBOUND_FROM_EMAIL}\n\n"
        f'If you prefer not to receive further messages, simply reply "no".\n'
    )
    return subject, body


BIG_PHARMA_DOMAINS = (
    "pfizer.com", "lilly.com", "novonordisk.com", "merck.com", "merckgroup.com",
    "roche.com", "astrazeneca.com", "novartis.com", "sanofi.com", "gsk.com",
    "bms.com", "abbvie.com", "boehringer-ingelheim.com", "bayer.com", "amgen.com",
    "gilead.com", "takeda.com", "jnj.com", "its.jnj.com", "regeneron.com",
    "modernatx.com", "biogen.com", "vertex.com", "vrtx.com", "eisai.com",
    "daiichisankyo.com", "astellas.com", "servier.com", "chiesi.com", "menarini.com",
    "almirall.com", "teva.com", "tevapharm.com", "viatris.com", "organon.com",
)


def _extract_pairs_from_core_json(it: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Extrae tuplas (email, aff, author_full) directamente del JSON core de Europe PMC sin descargar XML."""
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for au in it.get("authorList", {}).get("author", []):
        af_name = str(au.get("fullName") or f"{au.get('firstName','')} {au.get('lastName','')}").strip()
        affs = [str(a.get("affiliation") or "") for a in au.get("authorAffiliationDetailsList", {}).get("authorAffiliation", [])]
        aff_joined = " | ".join(x for x in affs if x).strip()
        ea = str(au.get("electronicAddress") or "").strip().lower()
        candidates = []
        if ea and "@" in ea:
            candidates.append(ea)
        for em in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,12}", aff_joined):
            candidates.append(em.lower().strip(".,;)"))
        for em in candidates:
            if em not in seen:
                seen.add(em)
                out.append((em, aff_joined, af_name))
    # Fallback regex sobre el bloque completo de afiliación
    blob = str(it.get("affiliation") or "")
    for em in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,12}", blob):
        eml = em.lower().strip(".,;)")
        if eml not in seen:
            seen.add(eml)
            out.append((eml, blob, ""))
    return out


def cmd_radar_usd_leads(limit: int = 15, create_drafts: bool = False, dry_run: bool = False) -> None:
    """Descubre hasta `limit` agencias MedComms y startups HealthTech globales (USD/EUR/GBP) con correo HTTP 200 verificado en PMC/Europe PMC OA (excluye academia y Big Pharma)."""
    seen_emails, seen_domains, seen_names = _existing_crm_keys()
    job_norms, _ = _existing_job_companies()
    job_domains = _existing_job_domains()
    for jd in job_domains:
        seen_domains.add(jd)
    for bp in BIG_PHARMA_DOMAINS:
        seen_domains.add(bp)
    queries = [
        'OPEN_ACCESS:y AND (cardiometabolic OR diabetes OR obesity OR "heart failure" OR "chronic kidney" OR GLP-1 OR semaglutide OR tirzepatide OR SGLT2 OR "real-world") AND (AFF:"OPEN Health" OR AFF:"Evidera" OR AFF:"IQVIA" OR AFF:"Trinity" OR AFF:"Cytel" OR AFF:"Analysis Group" OR AFF:"Lumanity" OR AFF:"Putnam" OR AFF:"Envision" OR AFF:"Avalere" OR AFF:"Precision" OR AFF:"Prime Global" OR AFF:"Oxford PharmaGenesis" OR AFF:"Fishawack" OR AFF:"Cactus" OR AFF:"RTI Health" OR AFF:"Kantar" OR AFF:"Clarivate" OR AFF:"MedThink" OR AFF:"Real Chemistry" OR AFF:"IPG Health" OR AFF:"Publicis Health" OR AFF:"Havas" OR AFF:"Medical Communications") AND PUB_YEAR:[2025 TO 2026]',
        'OPEN_ACCESS:y AND (cardiometabolic OR diabetes OR obesity OR hypertension OR "heart failure" OR "chronic kidney" OR GLP-1 OR semaglutide OR tirzepatide OR "real-world" OR telehealth OR "digital health") AND (AFF:"Helix" OR AFF:"Omada" OR AFF:"Komodo" OR AFF:"Flatiron" OR AFF:"Aetion" OR AFF:"Teladoc" OR AFF:"Twin Health" OR AFF:"Noom" OR AFF:"Calibrate" OR AFF:"Oviva" OR AFF:"TriNetX" OR AFF:"Veradigm" OR AFF:"ConcertAI" OR AFF:"Tempus" OR AFF:"Evidation" OR AFF:"Lark" OR AFF:"Hello Heart" OR AFF:"Dario" OR AFF:"Vida Health" OR AFF:"GoodRx" OR AFF:"Numan" OR AFF:"Eucalyptus" OR AFF:"Second Nature" OR AFF:"Yazio" OR AFF:"Ada Health" OR AFF:"K Health" OR AFF:"Carbon Health" OR AFF:"One Medical" OR AFF:"PicnicHealth" OR AFF:"Medable" OR AFF:"Science 37" OR AFF:"Triomics" OR AFF:"nference" OR AFF:"Verily") AND PUB_YEAR:[2025 TO 2026]',
        'OPEN_ACCESS:y AND ("real-world evidence" OR "digital health" OR "telehealth" OR "target trial") AND (cardiometabolic OR diabetes OR obesity OR GLP-1 OR "heart failure") AND (AFF:"Inc" OR AFF:"Ltd" OR AFF:"LLC" OR AFF:"GmbH") AND PUB_YEAR:[2025 TO 2026]',
    ]
    found_leads: list[dict[str, Any]] = []
    tried_pmcids: set[str] = set()

    for q in queries:
        if len(found_leads) >= limit:
            break
        url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urllib.parse.urlencode({
            "query": q,
            "format": "json",
            "resultType": "core",
            "pageSize": 100,
            "sort": "P_PDATE_D desc",
        })
        try:
            data = _fetch_json(url)
        except Exception as exc:
            print(f"WARN Europe PMC search failed: {exc}", file=sys.stderr)
            continue
        items = data.get("resultList", {}).get("result", [])
        # Priorizar ítems que ya traigan correo embebido en el JSON
        items.sort(key=lambda x: 1 if "@" in json.dumps(x) else 0, reverse=True)
        xml_fetches = 0
        for it in items:
            if len(found_leads) >= limit:
                break
            pmcid = str(it.get("pmcid") or "").strip()
            pmid = str(it.get("pmid") or "").strip()
            if not pmcid or pmcid in tried_pmcids:
                continue
            tried_pmcids.add(pmcid)
            aff_global = str(it.get("affiliation") or "")
            authors = it.get("authorList", {}).get("author", [])
            nested_affs = " | ".join(
                str(a.get("affiliation") or "")
                for au in authors
                for a in au.get("authorAffiliationDetailsList", {}).get("authorAffiliation", [])
            )
            aff_all = f"{aff_global} | {nested_affs}".strip(" |")
            if not aff_all:
                continue

            # 1) Extraer emails directo del JSON core
            triples = _extract_pairs_from_core_json(it)
            raw_xml = ""
            pmc_num = pmcid.upper().replace("PMC", "")
            xml_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={pmc_num}&retmode=xml"

            # 2) Filtrar candidatos prometedores antes de tocar fullTextXML
            viable = []
            for em, aff_ctx, au_full in triples:
                dom = em.split("@", 1)[1].lower()
                if em in seen_emails or dom in seen_domains:
                    continue
                if any(dom == bp or dom.endswith("." + bp) for bp in BIG_PHARMA_DOMAINS):
                    continue
                if any(bad in em for bad in ("editorial@", "office@", "permissions@", "support@", "info@jmir", "editor@", "noreply", "privacy@", "press@", "media@", "reprints@", "sales@", "careers@", "jobs@", "hr@", "admin@", "webmaster@")):
                    continue
                vert, _ = _classify_commercial_lead(em, aff_ctx or aff_all)
                if not vert:
                    continue
                viable.append((em, aff_ctx or aff_all, au_full, vert))

            # Fallback a fullTextXML solo si el JSON no traía email viable y no superamos 18 fetches XML por query
            if not viable and xml_fetches < 18:
                xml_fetches += 1
                try:
                    raw_xml = _fetch_raw(xml_url, retries=1).decode("utf-8", errors="ignore")
                except Exception:
                    continue
                for em, aff_ctx in _extract_commercial_emails_from_xml(raw_xml):
                    dom = em.split("@", 1)[1].lower()
                    if em in seen_emails or dom in seen_domains:
                        continue
                    if any(dom == bp or dom.endswith("." + bp) for bp in BIG_PHARMA_DOMAINS):
                        continue
                    if any(bad in em for bad in ("editorial@", "office@", "permissions@", "support@", "info@jmir", "editor@", "noreply", "privacy@", "press@", "media@", "reprints@", "sales@", "careers@", "jobs@", "hr@", "admin@", "webmaster@")):
                        continue
                    vert, _ = _classify_commercial_lead(em, aff_ctx or aff_all)
                    if not vert:
                        continue
                    viable.append((em, aff_ctx or aff_all, "", vert))

            chosen = None
            for em, aff_ctx, au_full, vert in viable:
                dom = em.split("@", 1)[1].lower()
                comp_name = _guess_company_name(aff_ctx, em)
                if NEGATIVE_AFF_RE.search(comp_name) and vert != "MEDCOMMS":
                    continue
                norm_name = re.sub(r"[^a-z0-9]", "", comp_name.lower())
                if norm_name in seen_names:
                    continue
                if _is_job_conflict(comp_name, em, job_norms, job_domains):
                    print(f"  SKIP JOB CONFLICT -> {comp_name} ({em}) — preferir vacante en Empleabilidad", flush=True)
                    continue
                # Verificación HTTP 200 literal en fullTextXML
                if not raw_xml:
                    try:
                        raw_xml = _fetch_raw(xml_url, retries=1).decode("utf-8", errors="ignore")
                    except Exception:
                        continue
                if em not in raw_xml.lower():
                    continue
                author_full = au_full
                if not author_full:
                    local_toks = [t for t in re.split(r"[._\-]", em.split("@", 1)[0]) if len(t) >= 3]
                    for au in authors:
                        ln = str(au.get("lastName") or "").lower()
                        if ln and any(t == ln or ln in t for t in local_toks):
                            author_full = str(au.get("fullName") or f"{au.get('firstName','')} {au.get('lastName','')}").strip()
                            break
                if not author_full and authors:
                    author_full = str(authors[-1].get("fullName") or "").strip()
                first_name = _guess_first_name(author_full, em)
                chosen = {
                    "company": comp_name[:80],
                    "domain": dom,
                    "email": em,
                    "decision_maker": f"{author_full} ({comp_name})" if author_full else comp_name,
                    "first_name": first_name,
                    "vertical": vert,
                    "offer": "S3_185" if vert == "MEDCOMMS" else "S2A_PILOTO",
                    "source_url": xml_url,
                    "pmc_url": f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/",
                    "pmcid": pmcid,
                    "pmid": pmid,
                    "paper_title": sanitize_single_line(str(it.get("title") or "")),
                    "journal": sanitize_single_line(str(it.get("journalTitle") or "Europe PMC OA")),
                    "year": str(it.get("pubYear") or "2026"),
                    "aff_ctx": aff_ctx[:260],
                }
                break
            if chosen:
                subj, body = _build_usd_outreach_email(chosen)
                errs = _check_outbound_text(subj, body)
                if errs:
                    print(f"  SKIP QA FAIL {chosen['company']}: {errs}", flush=True)
                    continue
                chosen["subject"] = subj
                chosen["body"] = body
                seen_emails.add(chosen["email"])
                seen_domains.add(chosen["domain"])
                seen_names.add(re.sub(r"[^a-z0-9]", "", chosen["company"].lower()))
                found_leads.append(chosen)
                print(f"  + [{len(found_leads):02d}/{limit}] {chosen['vertical']:10s} | {chosen['company']} | {chosen['email']} | {chosen['pmcid']}", flush=True)

    # Persistir en Notion DB3 y opcionalmente crear Gmail Drafts
    created_drafts = 0
    for ld in found_leads:
        draft_id = ""
        if create_drafts and not dry_run:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tf:
                tf.write(ld["body"])
                body_path = tf.name
            try:
                raw = _run_gmail_cli([
                    "mutate", "create-draft",
                    "--to", ld["email"],
                    "--from", OUTBOUND_FROM_EMAIL,
                    "--subject", ld["subject"],
                    "--body-file", body_path,
                    "--default-style", "",
                    "--json",
                ])
                draft_id = _parse_draft_id(raw)
                created_drafts += 1
            except Exception as exc:
                print(f"  WARN draft failed for {ld['email']}: {exc}", file=sys.stderr)
            finally:
                if os.path.exists(body_path):
                    os.remove(body_path)
            time.sleep(0.3)

        if not dry_run:
            notas = (
                f"Radar USD OA ({date.today().isoformat()}) | Paper: {ld['pmc_url']} | "
                f"Email verificado HTTP 200 en Europe PMC fullTextXML."
            )
            if draft_id:
                notas += f" | Gmail Draft ID: {draft_id}"
            props: dict[str, Any] = {
                "Empresa": {"title": [{"type": "text", "text": {"content": ld["company"][:100]}}]},
                "Tipo_Registro": {"select": {"name": "PROSPECTO"}},
                "Pipeline": {"select": {"name": "Consultoría Pulso RWE"}},
                "Vertical": {"select": {"name": ld["vertical"]}},
                "Canal": {"select": {"name": "EMAIL"}},
                "Idioma": {"select": {"name": "EN"}},
                "Estado": {"select": {"name": "NUEVO"}},
                "Oferta_Enviada": {"select": {"name": ld["offer"]}},
                "Dominio": {"rich_text": [{"type": "text", "text": {"content": ld["domain"]}}]},
                "Decisor": {"rich_text": [{"type": "text", "text": {"content": ld["decision_maker"][:180]}}]},
                "Correo": {"email": ld["email"]},
                "URL_Fuente_Correo": {"url": ld["source_url"]},
                "Asunto": {"rich_text": [{"type": "text", "text": {"content": ld["subject"][:180]}}]},
                "Senal_Compra": {"rich_text": [{"type": "text", "text": {"content": f"Publicación {ld['year']} ({ld['journal']}): {ld['paper_title'][:160]}"}}]},
                "Notas_Agente": {"rich_text": [{"type": "text", "text": {"content": notas[:1900]}}]},
                "Proxima_Accion": {"rich_text": [{"type": "text", "text": {"content": f"Borrador inicial listo en Gmail Drafts ({draft_id}) — confirmar envío" if draft_id else "Preparar borrador inicial y confirmar envío"}}]},
            }
            notion_request("POST", "/pages", {"parent": {"database_id": CRM_DB_ID}, "properties": props})

    print(f"OK radar-usd-leads: {len(found_leads)} leads verificados, {created_drafts} Gmail Drafts creados (dry_run={dry_run}).")


def cmd_prepare_fu_drafts(dry_run: bool = False) -> None:
    """Crea borradores Gmail en hilo (FU1 / FU2) para leads vencidos en DB3 sin enviar correos externos."""
    today = date.today()
    job_norms, _ = _existing_job_companies()
    job_domains = _existing_job_domains()
    rows = query_all_db(CRM_DB_ID, {"property": "Tipo_Registro", "select": {"equals": "PROSPECTO"}})
    created = 0
    for row in rows:
        p = row.get("properties", {})
        estado = get_page_prop_text(p.get("Estado", {}))
        canal = get_page_prop_text(p.get("Canal", {}))
        if canal != "EMAIL" or estado not in {"CONTACTADO_1", "FOLLOWUP_1"}:
            continue
        dt_field = "Fecha_Envio_1" if estado == "CONTACTADO_1" else "Fecha_FollowUp_1"
        min_days = 4 if estado == "CONTACTADO_1" else 6
        dt_raw = (p.get(dt_field, {}).get("date") or {}).get("start") or ""
        if not dt_raw:
            continue
        try:
            d0 = datetime.strptime(dt_raw[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        bd = _business_days_between(d0, today)
        if bd < min_days:
            continue

        emp = get_page_prop_text(p.get("Empresa", {}))
        em = get_page_prop_text(p.get("Correo", {})).strip()
        dec = get_page_prop_text(p.get("Decisor", {}))
        idioma = get_page_prop_text(p.get("Idioma", {})) or "EN"
        vert = get_page_prop_text(p.get("Vertical", {})) or "MEDCOMMS"
        thread_id = get_page_prop_text(p.get("Thread_ID", {})).strip()
        asunto = get_page_prop_text(p.get("Asunto", {})).strip()
        notas_prev = get_page_prop_text(p.get("Notas_Agente", {})).strip()
        fu_tag = "FU1" if estado == "CONTACTADO_1" else "FU2"

        if _is_job_conflict(emp, em, job_norms, job_domains):
            print(f"  SKIP JOB CONFLICT -> {emp} ({em}) — preferir vacante en Empleabilidad")
            if not dry_run:
                notion_request(
                    "PATCH",
                    f"/pages/{row['id']}",
                    {"properties": {"Proxima_Accion": {"rich_text": [{"type": "text", "text": {"content": "PAUSADO — Conflicto con vacante activa en Empleabilidad (priorizar empleo)"}}]}}},
                )
            continue

        if not em or f"{fu_tag} Draft ID:" in notas_prev:
            print(f"  SKIP {emp} (sin correo o ya tiene borrador {fu_tag})")
            continue

        # Verificar en Gmail si ya hay más de 1 mensaje en el hilo (respuesta recibida)
        if thread_id:
            try:
                th_out = _run_gmail_cli(["readonly", "get-thread", thread_id])
                if "--- Message 2 ---" in th_out:
                    print(f"  ALERTA RESPUESTA DETECTADA en hilo {thread_id} ({emp}) — omitir FU.")
                    continue
            except Exception as exc:
                print(f"  WARN no se pudo leer hilo {thread_id} ({emp}): {exc}", file=sys.stderr)

        # Nombre corto para saludo
        first = dec.split("—")[0].strip().split()[0] if dec else ""
        if first in {"Dr.", "Dr", "Dra.", "Dra"} and len(dec.split("—")[0].strip().split()) > 1:
            parts = dec.split("—")[0].strip().split()
            first = f"Dr. {parts[1]}" if len(parts) == 2 else f"Dr. {parts[-1]}"
        elif "," in first:
            first = first.rstrip(",")

        subj_re = asunto if asunto.lower().startswith("re:") else f"Re: {asunto}"
        if idioma == "ES":
            extra = (
                "matriz de elegibilidad I/E y diccionario de variables (referencia P0 USD 300 o S2a USD 625)"
                if vert in {"SMO", "HEALTHTECH"}
                else "síntesis técnica verificable con trazabilidad PMID/NCT (referencia P0 USD 300 o pieza S3 USD 185)"
            )
            body = (
                f"{first or 'Hola'},\n\n"
                f"Retomo brevemente mi nota anterior por si no llegó en el momento oportuno. "
                f"Si en {emp} se acerca una ventana de protocolo, publicación o revisión bibliográfica, puedo apoyarlos con un alcance acotado de {extra}, usando únicamente fuentes públicas o borradores sin datos identificables.\n\n"
                f"Actualicé el portafolio con una calculadora rápida de alcance y referencias (en USD/COP) en: {PORTFOLIO_URL}#calculadora\n\n"
                f"¿Tiene sentido que les comparta una muestra de 2 páginas esta semana?\n\n"
                f"Lucas Felipe González García, MD\n"
                f"Pulso RWE | {OUTBOUND_FROM_EMAIL}\n\n"
                f'Si prefieres no recibir más correos, solo responde "no".\n'
            )
        else:
            extra = (
                "an I/E eligibility matrix and variable dictionary review (reference: $300 USD P0 pilot or $625 USD S2a)"
                if vert in {"SMO", "HEALTHTECH"}
                else "traceable cardiometabolic or RWE synthesis pieces (reference: $185 USD S3 piece or $300 USD bounded P0 pilot)"
            )
            body = (
                f"{first or 'Hi'},\n\n"
                f"Following up briefly in case my previous note landed at a busy time. "
                f"If {emp} has an upcoming protocol, registry, or medical writing bottleneck, I can step in on {extra} using strictly public sources or patient-free drafts.\n\n"
                f"I also added a concise interactive scope & fee estimator to my public portfolio: {PORTFOLIO_URL}#calculadora\n\n"
                f"Would a quick 2-page sample be helpful to keep on file?\n\n"
                f"Lucas Felipe González García, MD\n"
                f"Pulso RWE | {OUTBOUND_FROM_EMAIL}\n\n"
                f'If you prefer not to receive further messages, simply reply "no".\n'
            )

        errs = _check_outbound_text(subj_re, body)
        if errs:
            print(f"  BLOCK QA {emp}: {errs}")
            continue

        draft_id = ""
        if not dry_run:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tf:
                tf.write(body)
                bp = tf.name
            try:
                cmd = [
                    "mutate", "create-draft",
                    "--to", em,
                    "--from", OUTBOUND_FROM_EMAIL,
                    "--subject", subj_re,
                    "--body-file", bp,
                    "--default-style", "",
                    "--json",
                ]
                if thread_id:
                    cmd.extend(["--thread", thread_id])
                draft_id = _parse_draft_id(_run_gmail_cli(cmd))
            finally:
                if os.path.exists(bp):
                    os.remove(bp)

            new_notas = f"{notas_prev} | {fu_tag} Draft ID: {draft_id} ({today.isoformat()})".strip(" |")
            notion_request(
                "PATCH",
                f"/pages/{row['id']}",
                {
                    "properties": {
                        "Notas_Agente": {"rich_text": [{"type": "text", "text": {"content": new_notas[:1900]}}]},
                        "Proxima_Accion": {"rich_text": [{"type": "text", "text": {"content": f"Borrador {fu_tag} listo en Gmail Drafts ({draft_id}) — confirmar envío"}}]},
                    }
                },
            )
            created += 1
            time.sleep(0.25)
        print(f"  + {fu_tag} DRAFT -> {emp} | {em} | {bd}d háb. | draft={draft_id or 'DRY'}")
    print(f"OK prepare-fu-drafts: {created} borradores creados (dry_run={dry_run}).")


def cmd_send_drafts(draft_ids_csv: str, confirm_send: bool = False) -> None:
    """Envía borradores pre-aprobados por lote y actualiza DB3 atómicamente. Exige --confirm-send.
    Aplica restricción cruzada estricta: bloquea envío si la empresa tiene vacante activa en Empleabilidad Pharma/CRO."""
    if not confirm_send:
        raise SystemExit("BLOCKED: se requiere --confirm-send explícito después de aprobación del usuario.")
    today_iso = date.today().isoformat()
    ids = [x.strip() for x in draft_ids_csv.split(",") if x.strip()]
    job_norms, _ = _existing_job_companies()
    job_domains = _existing_job_domains()
    crm_rows = query_all_db(CRM_DB_ID, {"property": "Tipo_Registro", "select": {"equals": "PROSPECTO"}})
    sent = 0
    blocked = 0
    for did in ids:
        matched_row = None
        for row in crm_rows:
            notas = get_page_prop_text(row.get("properties", {}).get("Notas_Agente", {}))
            if did in notas:
                matched_row = row
                break
        if matched_row is not None:
            mp = matched_row.get("properties", {})
            emp_name = get_page_prop_text(mp.get("Empresa", {}))
            emp_email = get_page_prop_text(mp.get("Correo", {}))
            if _is_job_conflict(emp_name, emp_email, job_norms, job_domains):
                blocked += 1
                notion_request(
                    "PATCH",
                    f"/pages/{matched_row['id']}",
                    {"properties": {"Proxima_Accion": {"rich_text": [{"type": "text", "text": {"content": "BLOQUEADO — Conflicto con vacante activa en Empleabilidad (priorizar empleo)"}}]}}},
                )
                print(f"  BLOCKED (JOB CONFLICT) -> draft={did} | {emp_name} ({emp_email})")
                continue

        raw = _run_gmail_cli(["mutate", "send-draft", did, "--json"])
        try:
            res = json.loads(raw)
            tid = str(res.get("threadId") or "")
        except Exception:
            tid = ""
        if matched_row is not None:
            p = matched_row.get("properties", {})
            cur_est = get_page_prop_text(p.get("Estado", {}))
            if cur_est == "CONTACTADO_1":
                patch_props = {
                    "Estado": {"select": {"name": "FOLLOWUP_1"}},
                    "Fecha_FollowUp_1": {"date": {"start": today_iso}},
                    "Proxima_Accion": {"rich_text": [{"type": "text", "text": {"content": "Esperar respuesta (FU2 en 6 días hábiles)"}}]},
                }
            elif cur_est == "FOLLOWUP_1":
                patch_props = {
                    "Estado": {"select": {"name": "FOLLOWUP_2"}},
                    "Fecha_FollowUp_2": {"date": {"start": today_iso}},
                    "Proxima_Accion": {"rich_text": [{"type": "text", "text": {"content": "Cerrar si no hay respuesta en 14 días hábiles"}}]},
                }
            else:
                patch_props = {
                    "Estado": {"select": {"name": "CONTACTADO_1"}},
                    "Fecha_Envio_1": {"date": {"start": today_iso}},
                    "Proxima_Accion": {"rich_text": [{"type": "text", "text": {"content": "Esperar respuesta (FU1 en 4 días hábiles)"}}]},
                }
            if tid and not get_page_prop_text(p.get("Thread_ID", {})):
                patch_props["Thread_ID"] = {"rich_text": [{"type": "text", "text": {"content": tid}}]}
            notion_request("PATCH", f"/pages/{matched_row['id']}", {"properties": patch_props})
        sent += 1
        print(f"  SENT -> draft={did} thread={tid}" + (f" ({get_page_prop_text(matched_row.get('properties',{}).get('Empresa',{}))})" if matched_row else ""), flush=True)
    print(f"OK send-drafts: {sent} enviados, {blocked} bloqueados por conflicto con Empleabilidad.")


JOB_FIT_KEYWORDS = re.compile(
    r"\b(?:clinical\s+research|clinical\s+trial|real[\s\-]*world|rwe|medical\s+affairs|"
    r"medical\s+writer|medical\s+writing|scientific\s+writer|chart\s+review|medical\s+record|"
    r"clinical\s+data|pharmacovigilance|drug\s+safety|clinical\s+abstractor|data\s+abstractor|"
    r"medical\s+review|physician\s+review|medical\s+monitor|clinical\s+scientist|"
    r"evidence\s+synthesis|outcomes\s+research|heor|epidemiolog|cardiometabolic|patient\s+recruitment|"
    r"site\s+selection|protocol|cta\b|cra\b|crc\b|medical\s+science\s+liaison|msl\b|medical\s+editor)\b",
    re.IGNORECASE,
)

JOB_GEO_OK = re.compile(
    r"\b(?:remote|worldwide|global|anywhere|latin\s+america|latam|colombia|south\s+america|emea|americas|intl|international|distributed|home[\s\-]*based)\b",
    re.IGNORECASE,
)

JOB_BAD_TITLES = re.compile(
    r"\b(?:nurse|rn\b|lpn|pharmacist|dentist|veterinar|sales\s+rep|account\s+executive|engineer|devops|software|frontend|backend|data\s+engineer|designer|recruiter|legal\s+counsel|payroll|accountant|receptionist)\b",
    re.IGNORECASE,
)

GREENHOUSE_BOARDS = [
    "concertai", "aetion", "medidata", "tempus", "evidation",
    "medable", "triomics", "klickhealth", "openhealth", "guardanthealth",
    "colorhealth",
]


def _score_job(title: str, location: str, desc: str) -> int:
    if JOB_BAD_TITLES.search(title):
        return 0
    if re.search(r"\b(?:senior|sr\.?|director|vp\b|vice\s+president|chief|head\s+of|principal|staff)\b", title, re.IGNORECASE):
        return 0
    if not JOB_FIT_KEYWORDS.search(title) and not JOB_FIT_KEYWORDS.search(desc[:500]):
        return 0
    score = 0
    if JOB_FIT_KEYWORDS.search(title):
        score += 4
    if re.search(r"chart\s+review|abstractor|patient\s+recruitment|medical\s+writer|rwe|real[\s\-]*world|medical\s+affairs|pharmacovigilance|evidence|clinical\s+data|clinical\s+research", title, re.IGNORECASE):
        score += 3
    if re.search(r"\b(?:junior|jr\.?|associate|assistant|coordinator|trainee|entry|fellow|specialist\s+i\b|sub[\s\-]*investigator|cta\b|crc\b|drug\s+safety|pharmacovigilance|medical\s+information|chart\s+review|abstractor)\b", title, re.IGNORECASE):
        score += 3
    if re.search(r"\bmanager\b", title, re.IGNORECASE) and not re.search(r"\b(?:project\s+coordinator|case\s+manager)\b", title, re.IGNORECASE):
        score -= 4
    if JOB_GEO_OK.search(location):
        score += 3
    if re.search(r"latam|latin\s+america|colombia|worldwide|anywhere|global", location, re.IGNORECASE):
        score += 3
    if re.search(r"\b(?:md|physician|medical\s+doctor|bilingual|spanish)\b", desc, re.IGNORECASE):
        score += 2
    if re.search(r"\b(?:us\s+only|united\s+states\s+only|uk\s+only|eu\s+only|onsite|on-site|hybrid\s+in\s+boston|hybrid\s+in\s+nyc)\b", location + " " + desc[:300], re.IGNORECASE):
        score -= 2
    return max(0, score)


def cmd_scan_jobs(limit: int = 8, dry_run: bool = False) -> None:
    """Escanea APIs públicas (Remotive, Arbeitnow, Greenhouse no-Pulso) para vacantes remotas MD junior/RWE/Drug Safety/Chart Review."""
    _, _, seen_names = _existing_crm_keys()
    pulso_norms, pulso_domains, _ = _existing_pulso_b2b_companies()
    seen_urls: set[str] = set()
    for row in query_all_db(CRM_DB_ID):
        u = get_page_prop_text(row.get("properties", {}).get("Enlace_Propuesta", {})).strip().lower()
        if u:
            seen_urls.add(u)

    candidates: list[dict[str, Any]] = []

    # 1. Remotive public API
    for q in ("medical", "clinical", "research"):
        try:
            data = _fetch_json("https://remotive.com/api/remote-jobs?" + urllib.parse.urlencode({"search": q, "limit": 25}))
            for j in data.get("jobs", []):
                title = sanitize_single_line(str(j.get("title") or ""))
                comp = sanitize_single_line(str(j.get("company_name") or ""))
                loc = sanitize_single_line(str(j.get("candidate_required_location") or "Remote"))
                url = str(j.get("url") or "").strip()
                desc = sanitize_single_line(re.sub(r"<[^>]+>", " ", str(j.get("description") or "")))
                sc = _score_job(title, loc, desc)
                if sc >= 5 and url:
                    candidates.append({"source": "Remotive", "company": comp, "title": title, "location": loc, "url": url, "score": sc, "sal": str(j.get("salary") or "")})
        except Exception as exc:
            print(f"WARN Remotive ({q}): {exc}", file=sys.stderr)

    # 2. Arbeitnow public API
    try:
        data = _fetch_json("https://www.arbeitnow.com/api/job-board-api")
        for j in data.get("data", []):
            title = sanitize_single_line(str(j.get("title") or ""))
            comp = sanitize_single_line(str(j.get("company_name") or ""))
            loc = ("Remote - " if j.get("remote") else "") + sanitize_single_line(str(j.get("location") or ""))
            url = str(j.get("url") or "").strip()
            desc = sanitize_single_line(re.sub(r"<[^>]+>", " ", str(j.get("description") or "")))
            sc = _score_job(title, loc, desc)
            if sc >= 5 and url:
                candidates.append({"source": "Arbeitnow", "company": comp, "title": title, "location": loc, "url": url, "score": sc, "sal": ""})
    except Exception as exc:
        print(f"WARN Arbeitnow: {exc}", file=sys.stderr)

    # 3. Greenhouse public CRO / HealthTech boards (excluidos prospectos Pulso RWE B2B)
    for board in GREENHOUSE_BOARDS:
        if _is_pulso_b2b_conflict(board, f"https://boards.greenhouse.io/{board}/", pulso_norms, pulso_domains):
            print(f"  SKIP BOARD (PULSO RWE B2B) -> {board}")
            continue
        try:
            data = _fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs")
            for j in data.get("jobs", []):
                title = sanitize_single_line(str(j.get("title") or ""))
                loc = sanitize_single_line(str((j.get("location") or {}).get("name") or ""))
                url = str(j.get("absolute_url") or "").strip()
                if not JOB_FIT_KEYWORDS.search(title):
                    continue
                sc = _score_job(title, loc, f"{board} {title} {loc}")
                if sc >= 5 and url:
                    candidates.append({"source": f"Greenhouse:{board}", "company": board.title(), "title": title, "location": loc, "url": url, "score": sc, "sal": ""})
        except Exception:
            continue

    # Deduplicar, aplicar firewall inverso Pulso RWE B2B y ordenar por score (máx. 2 roles por empresa)
    deduped: list[dict[str, Any]] = []
    local_urls: set[str] = set(seen_urls)
    company_counts: dict[str, int] = {}
    skipped_pulso = 0
    candidates.sort(key=lambda x: x["score"], reverse=True)
    for c in candidates:
        if _is_pulso_b2b_conflict(c["company"], c["url"], pulso_norms, pulso_domains):
            skipped_pulso += 1
            print(f"  SKIP PULSO RWE CONFLICT -> {c['company']} | {c['title']} ({c['url']})")
            continue
        ul = c["url"].lower()
        key = f"{c['company']} — {c['title']}"[:95]
        norm_k = re.sub(r"[^a-z0-9]", "", key.lower())
        norm_comp = re.sub(r"[^a-z0-9]", "", c["company"].lower())
        if ul in local_urls or norm_k in seen_names:
            continue
        if company_counts.get(norm_comp, 0) >= 2:
            continue
        local_urls.add(ul)
        seen_names.add(norm_k)
        company_counts[norm_comp] = company_counts.get(norm_comp, 0) + 1
        deduped.append(c)
        if len(deduped) >= limit:
            break

    added = 0
    for c in deduped:
        pitch = (
            f"Hi {c['company']} Hiring Team, I am a General Physician (MD, Manizales, Colombia; Spanish native / English B2) "
            f"with hands-on experience screening 400+ hospital EMR charts (~300 eligible participants identified) and reviewing "
            f"200+ patient records across a 10-year retrospective institutional archive. I currently lead outpatient Cardiovascular Risk "
            f"and TB programs (ICH-GCP training in progress) and publish verifiable cardiometabolic RWE syntheses. "
            f"Portfolio: {PORTFOLIO_URL} | Apply: {c['url']}"
        )
        if not dry_run:
            props: dict[str, Any] = {
                "Empresa": {"title": [{"type": "text", "text": {"content": f"{c['company']} — {c['title']}"[:100]}}]},
                "Tipo_Registro": {"select": {"name": "ESTRATEGICO"}},
                "Pipeline": {"select": {"name": "Empleabilidad Pharma/CRO"}},
                "Etapa": {"select": {"name": "Identificado"}},
                "Prioridad": {"select": {"name": "Alta" if c["score"] >= 8 else "Media"}},
                "Fuente_Lead": {"select": {"name": "Postulación Directa"}},
                "Rol_o_Oferta": {"rich_text": [{"type": "text", "text": {"content": f"{c['title']} ({c['location']})"[:180]}}]},
                "Enlace_Propuesta": {"url": c["url"]},
                "CV_ATS_Usado": {"url": CV_GT_DRIVE_URL},
                "Notas_Comerciales": {"rich_text": [{"type": "text", "text": {"content": (f"[Score {c['score']} | {c['source']}] " + (f"Sal: {c['sal']} | " if c['sal'] else "") + pitch)[:1900]}}]},
                "Proxima_Accion": {"rich_text": [{"type": "text", "text": {"content": "Enviar postulación con CV Ground Truth GT2027 (enlazado)"}}]},
            }
            notion_request("POST", "/pages", {"parent": {"database_id": CRM_DB_ID}, "properties": props})
            added += 1
        print(f"  + [score={c['score']}] {c['company']} | {c['title']} | {c['location']} | {c['url']}")
    print(f"OK scan-jobs: {len(candidates)} coincidencias crudas, {len(deduped)} nuevas guardadas en DB3 (dry_run={dry_run}).")


def cmd_check_firewall(company: str = "", domain: str = "", audit_all: bool = False) -> None:
    """Verifica exclusión mutua bidireccional entre Empleabilidad MD 2027 y Pulso RWE B2B (Notion DB3)."""
    job_norms, _ = _existing_job_companies()
    job_domains = _existing_job_domains()
    pulso_norms, pulso_domains, pulso_labels = _existing_pulso_b2b_companies()

    if audit_all:
        _, emp_domains, emp_labels = _load_employment_reserved()
        data = json.loads(EMPLOYMENT_RESERVED_PATH.read_text(encoding="utf-8")) if EMPLOYMENT_RESERVED_PATH.exists() else {}
        conflicts: list[dict[str, str]] = []
        for item in data.get("reserved_companies", []):
            comp = str(item.get("company") or "")
            doms = item.get("domains", [])
            hit = False
            for d in doms:
                if _is_pulso_b2b_conflict(comp, d, pulso_norms, pulso_domains):
                    conflicts.append({"company": comp, "domain": d, "reason": "PULSO_RWE_B2B"})
                    hit = True
                    break
            if not hit and not doms and _is_pulso_b2b_conflict(comp, "", pulso_norms, pulso_domains):
                conflicts.append({"company": comp, "domain": "", "reason": "PULSO_RWE_B2B"})
        res = {
            "employment_reserved_count": len(emp_labels),
            "pulso_b2b_count": len(pulso_labels),
            "conflicts_count": len(conflicts),
            "conflicts": conflicts,
        }
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if conflicts:
            raise SystemExit(2)
        return

    if _is_pulso_b2b_conflict(company, domain, pulso_norms, pulso_domains):
        print("BLOCKED_BY_PULSO_RWE_B2B")
        return
    if _is_job_conflict(company, domain, job_norms, job_domains):
        print("BLOCKED_BY_EMPLOYMENT")
        return
    print("FREE")


def main() -> None:
    parser = argparse.ArgumentParser(description="Pharma OS / Pulso RWE — Motor Unificado")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sync-portfolio", help="Sincroniza DB2 -> pulso_rwe_deliverables.json e index.html (sin Blindada)")
    sub.add_parser("weekly-summary", help="Actualiza callout Resumen Semanal 3 Ejes en Notion Root")

    p_auto = sub.add_parser("auto-promote-qa", help="Auto-promueve lotes 'Por Aprobar' con QA OK + Ground Truth a 'Copy Aprobado'")
    p_auto.add_argument("--dry-run", action="store_true")

    p_scan = sub.add_parser("scan-literature", help="Radar PubMed + ClinicalTrials.gov + Europe PMC OA -> Banco de Temas")
    p_scan.add_argument("--per-query", type=int, default=4)
    p_scan.add_argument("--limit", type=int, default=6)
    p_scan.add_argument("--dry-run", action="store_true")

    p_usd = sub.add_parser("radar-usd-leads", help="Radar global MedComms & HealthTech USD/EUR (Europe PMC OA HTTP 200) -> DB3 + Gmail Drafts")
    p_usd.add_argument("--limit", type=int, default=15)
    p_usd.add_argument("--create-drafts", action="store_true")
    p_usd.add_argument("--dry-run", action="store_true")

    p_fu = sub.add_parser("prepare-fu-drafts", help="Crea borradores Gmail en hilo (FU1/FU2) para leads vencidos DB3")
    p_fu.add_argument("--dry-run", action="store_true")

    p_snd = sub.add_parser("send-drafts", help="Envía borradores aprobados por ID y actualiza DB3 (requiere --confirm-send)")
    p_snd.add_argument("--draft-ids", required=True, help="Lista separada por comas")
    p_snd.add_argument("--confirm-send", action="store_true")

    p_jobs = sub.add_parser("scan-jobs", help="Escanea vacantes remotas CRO/RWE/Medical Affairs/Chart Review -> DB3")
    p_jobs.add_argument("--limit", type=int, default=8)
    p_jobs.add_argument("--dry-run", action="store_true")

    p_fw = sub.add_parser("check-firewall", help="Verifica exclusión mutua bidireccional Empleabilidad <-> Pulso RWE B2B")
    p_fw.add_argument("--company", default="")
    p_fw.add_argument("--domain", default="")
    p_fw.add_argument("--audit-all", action="store_true")

    p_fetch = sub.add_parser("fetch-approved", help="Extrae lotes 'Copy Aprobado' de DB2")
    p_fetch.add_argument("--page-id")
    p_fetch.add_argument("--lote-id")
    p_fetch.add_argument("--estado", default="Copy Aprobado")
    p_fetch.add_argument("--output", default="/tmp/pharma_os_phase2/manifest.json")

    p_qa = sub.add_parser("qa-check", help="Valida rigor científico y Ground Truth de DB2")
    p_qa.add_argument("--page-id")
    p_qa.add_argument("--lote-id")
    p_qa.add_argument("--update-notion", action="store_true")

    p_slides = sub.add_parser("render-slides", help="Renderiza PDF LinkedIn EN en Google Slides y sube a Drive")
    p_slides.add_argument("--manifest", default="/tmp/pharma_os_phase2/manifest.json")
    p_slides.add_argument("--lote-id")
    p_slides.add_argument("--template-id", default=SLIDES_TEMPLATE_ID)
    p_slides.add_argument("--archive-folder", default=ARCHIVE_FOLDER_ID)
    p_slides.add_argument("--deliverables-folder", default=DELIVERABLES_FOLDER_ID)
    p_slides.add_argument("--output", default="/tmp/pharma_os_phase2/manifest.json")

    p_canva = sub.add_parser("build-canva-ops", help="Construye operaciones Canva edit-design desde read-design JSON")
    p_canva.add_argument("--manifest", default="/tmp/pharma_os_phase2/manifest.json")
    p_canva.add_argument("--lote-id")
    p_canva.add_argument("--read-json", required=True)
    p_canva.add_argument("--output-dir", default="/tmp/pharma_os_phase2/canva_ops")

    p_up = sub.add_parser("upload-canva-pdf", help="Sube PDF Canva ES a Drive y actualiza manifiesto")
    p_up.add_argument("--manifest", default="/tmp/pharma_os_phase2/manifest.json")
    p_up.add_argument("--lote-id")
    p_up.add_argument("--pdf-path", required=True)
    p_up.add_argument("--deliverables-folder", default=DELIVERABLES_FOLDER_ID)
    p_up.add_argument("--output", default="/tmp/pharma_os_phase2/manifest.json")

    p_sync = sub.add_parser("sync-notion", help="Sincroniza URLs/estado final en DB2 y refresca portafolio")
    p_sync.add_argument("--manifest", default="/tmp/pharma_os_phase2/manifest.json")
    p_sync.add_argument("--lote-id")
    p_sync.add_argument("--estado", default="PDF Generado")
    p_sync.add_argument("--linkedin-pdf-url")
    p_sync.add_argument("--canva-edit-url")
    p_sync.add_argument("--ig-pdf-url")
    p_sync.add_argument("--nota")
    p_sync.add_argument("--skip-portfolio", action="store_true")
    p_sync.add_argument("--skip-github", action="store_true")

    p_oqa = sub.add_parser("outbound-qa", help="Valida asunto y cuerpo outbound pre-envío")
    p_oqa.add_argument("--subject", default="")
    p_oqa.add_argument("--body", default="")
    p_oqa.add_argument("--body-file")
    p_oqa.add_argument("--email")
    p_oqa.add_argument("--source-url")
    p_oqa.add_argument("--check-db3", action="store_true")

    p_drf = sub.add_parser("draft-from-validated", help="Lista temas 'Validado' sin duplicados en DB2")
    p_drf.add_argument("--limit", type=int, default=2)

    args = parser.parse_args()
    repo_root = Path(__file__).resolve().parents[2]
    if args.cmd == "sync-portfolio":
        cmd_sync_portfolio(repo_root)
    elif args.cmd == "weekly-summary":
        cmd_weekly_summary()
    elif args.cmd == "auto-promote-qa":
        cmd_auto_promote_qa(dry_run=args.dry_run)
    elif args.cmd == "scan-literature":
        cmd_scan_literature(per_query=args.per_query, limit=args.limit, dry_run=args.dry_run)
    elif args.cmd == "radar-usd-leads":
        cmd_radar_usd_leads(limit=args.limit, create_drafts=args.create_drafts, dry_run=args.dry_run)
    elif args.cmd == "prepare-fu-drafts":
        cmd_prepare_fu_drafts(dry_run=args.dry_run)
    elif args.cmd == "send-drafts":
        cmd_send_drafts(args.draft_ids, confirm_send=args.confirm_send)
    elif args.cmd == "scan-jobs":
        cmd_scan_jobs(limit=args.limit, dry_run=args.dry_run)
    elif args.cmd == "check-firewall":
        cmd_check_firewall(company=args.company, domain=args.domain, audit_all=args.audit_all)
    elif args.cmd == "fetch-approved":
        cmd_fetch_approved(args)
    elif args.cmd == "qa-check":
        cmd_qa_check(args)
    elif args.cmd == "render-slides":
        cmd_render_slides(args)
    elif args.cmd == "build-canva-ops":
        cmd_build_canva_ops(args)
    elif args.cmd == "upload-canva-pdf":
        cmd_upload_canva_pdf(args)
    elif args.cmd == "sync-notion":
        cmd_sync_notion(args)
    elif args.cmd == "outbound-qa":
        cmd_outbound_qa(args)
    elif args.cmd == "draft-from-validated":
        cmd_draft_from_validated(args)


if __name__ == "__main__":
    main()
