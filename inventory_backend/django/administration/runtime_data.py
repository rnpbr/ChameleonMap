import hashlib
import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import escape
from struct import pack
from urllib.parse import quote_plus

import pandas as pd
import requests
from azure.identity import AzureCliCredential, DefaultAzureCredential
from django.core.cache import cache
from sqlalchemy import create_engine, event


FABRIC_SQL_SERVER = os.environ["FABRIC_SQL_SERVER"]
FABRIC_DATABASE = os.environ["FABRIC_DATABASE"]
FABRIC_TABLE = os.environ["FABRIC_TABLE"]
FABRIC_SQL_QUERY = f"""
SELECT
    sg_instituicao,
    nm_instituicao,
    nm_instituicao_completo,
    COUNT(*) AS qt_bolsistas
FROM {FABRIC_TABLE}
WHERE nm_instituicao IS NOT NULL
GROUP BY sg_instituicao, nm_instituicao, nm_instituicao_completo
ORDER BY qt_bolsistas DESC
"""
FABRIC_PROJECTS_QUERY = f"""
SELECT
    cd_projeto,
    nm_projeto,
    sg_instituicao,
    nm_instituicao,
    nm_instituicao_completo,
    COUNT(*) AS qt_bolsistas
FROM {FABRIC_TABLE}
WHERE cd_projeto IS NOT NULL AND nm_instituicao IS NOT NULL
GROUP BY cd_projeto, nm_projeto, sg_instituicao, nm_instituicao, nm_instituicao_completo
ORDER BY cd_projeto, qt_bolsistas DESC
"""
SQL_COPT_SS_ACCESS_TOKEN = 1256
SQL_SCOPE = os.environ.get("FABRIC_SQL_SCOPE", "https://database.windows.net/.default")
CACHE_KEY = "bolsistas-runtime-map-data"
CACHE_TIMEOUT_SECONDS = 300
GEOCODE_CACHE_TIMEOUT_SECONDS = 30 * 24 * 60 * 60


def build_connection_string():
    return (
        "Driver={ODBC Driver 17 for SQL Server};"
        f"Server={FABRIC_SQL_SERVER},1433;"
        f"Database={FABRIC_DATABASE};"
        "Encrypt=yes;"
        "TrustServerCertificate=no;"
    )


def get_credential():
    if os.environ.get("AZURE_CLIENT_ID"):
        return DefaultAzureCredential()
    return AzureCliCredential()


def fetch_institutions():
    connection_string = build_connection_string()
    engine = create_engine(
        "mssql+pyodbc:///?odbc_connect=" + quote_plus(connection_string),
        connect_args={"timeout": 30},
    )
    credential = get_credential()

    @event.listens_for(engine, "do_connect")
    def provide_access_token(dialect, conn_rec, cargs, cparams):
        token = credential.get_token(SQL_SCOPE).token.encode("utf-16-le")
        cparams["attrs_before"] = {
            SQL_COPT_SS_ACCESS_TOKEN: pack("<I", len(token)) + token
        }

    with engine.connect() as conn:
        return pd.read_sql(FABRIC_SQL_QUERY, conn)


def fetch_projects():
    connection_string = build_connection_string()
    engine = create_engine(
        "mssql+pyodbc:///?odbc_connect=" + quote_plus(connection_string),
        connect_args={"timeout": 30},
    )
    credential = get_credential()

    @event.listens_for(engine, "do_connect")
    def provide_access_token(dialect, conn_rec, cargs, cparams):
        token = credential.get_token(SQL_SCOPE).token.encode("utf-16-le")
        cparams["attrs_before"] = {
            SQL_COPT_SS_ACCESS_TOKEN: pack("<I", len(token)) + token
        }

    with engine.connect() as conn:
        return pd.read_sql(FABRIC_PROJECTS_QUERY, conn)


def text_value(value):
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


def institution_city(row):
    complete_name = text_value(row.get("nm_instituicao_completo"))
    parts = [part.strip() for part in re.split(r"\s+-\s+", complete_name) if part.strip()]
    return parts[-1] if len(parts) > 1 else ""


def normalized_text(value):
    return (
        unicodedata.normalize("NFKD", text_value(value))
        .encode("ascii", "ignore")
        .decode("ascii")
        .casefold()
    )


def project_label_for_name(project_name):
    project_name = re.sub(r"\s+", " ", text_value(project_name))
    parts = [
        part.strip()
        for part in re.split(r"\s+-\s+", project_name)
        if part.strip()
    ]
    return parts[-1] if parts else project_name


def name_with_student_count(name, student_count):
    return f"{name} ({student_count})"


def geocode_institution(row):
    institution_name = text_value(row.get("nm_instituicao"))
    if not institution_name:
        institution_name = text_value(row.get("nm_instituicao_completo"))
    if not institution_name:
        return None

    city = institution_city(row)

    institution_key_value = f"{institution_name}|{city}".casefold()
    institution_key = hashlib.sha256(institution_key_value.encode("utf-8")).hexdigest()
    cache_key = "institution-geocode:" + institution_key
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    abbreviation = text_value(row.get("sg_instituicao")).upper()
    if not abbreviation:
        first_word = institution_name.split(maxsplit=1)[0].strip("-.")
        if first_word.isalpha() and 2 <= len(first_word) <= 5:
            abbreviation = first_word.upper()

    queries = []
    if abbreviation and city:
        queries.append(f"{abbreviation} campus {city}, Brasil")
    queries.append(
        f"{institution_name}, {city}, Brasil" if city else f"{institution_name}, Brasil"
    )
    candidate = None

    for query in queries:
        try:
            response = requests.get(
                "https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/findAddressCandidates",
                params={
                    "SingleLine": query,
                    "f": "json",
                    "outFields": "Match_addr,City,Country",
                    "maxLocations": 10,
                },
                timeout=15,
            )
            response.raise_for_status()
            candidates = response.json().get("candidates", [])
        except (requests.RequestException, ValueError):
            continue

        if not city:
            candidate = candidates[0] if candidates else None
        else:
            expected_city = normalized_text(city)
            candidate = next(
                (
                    result for result in candidates
                    if normalized_text(result.get("attributes", {}).get("City"))
                    == expected_city
                ),
                None,
            )
        if candidate is not None:
            break

    if candidate is None:
        return None

    location = candidate.get("location", {})
    if "x" not in location or "y" not in location:
        return None

    coordinates = {
        "latitude": float(location["y"]),
        "longitude": float(location["x"]),
    }
    cache.set(cache_key, coordinates, GEOCODE_CACHE_TIMEOUT_SECONDS)
    return coordinates


def tag_color(seed):
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    hue_offset = digest[0] % 360
    r = 90 + (digest[1] % 166)
    g = 90 + (digest[2] % 166)
    b = 90 + (digest[3] % 166)
    if hue_offset < 0:
        return "#168aad"
    return "#{:02x}{:02x}{:02x}".format(r, g, b)


def build_runtime_payload():
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached

    institutions = fetch_institutions()
    projects = fetch_projects()
    institution_menu_group_id = 1000001
    institution_menu_id = 1000002
    project_menu_group_id = 1000003
    project_menu_id = 1000004

    locations = []
    tags = []

    institution_rows = institutions.to_dict("records")
    geocoded_rows = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = {
            executor.submit(geocode_institution, row): index
            for index, row in enumerate(institution_rows)
        }
        for future in as_completed(futures):
            index = futures[future]
            geocoded_rows[index] = future.result()

    for index, row in enumerate(institution_rows):
        coordinates = geocoded_rows[index]
        if coordinates is None:
            continue

        location_id = 2000000 + index
        tag_id = 3000000 + index
        institution_name = text_value(row.get("nm_instituicao_completo"))
        if not institution_name:
            institution_name = text_value(row.get("nm_instituicao"))
        abbreviation = text_value(row.get("sg_instituicao"))
        city = institution_city(row)
        menu_name = abbreviation or institution_name
        if city:
            menu_name = f"{menu_name} - {city}" if menu_name else city
        student_count = int(row["qt_bolsistas"] or 0)
        institution_menu_name = name_with_student_count(menu_name, student_count)
        institution_details = [f"Instituição: {escape(institution_name)}"]
        if abbreviation:
            institution_details.append(f"Sigla: {escape(abbreviation)}")
        if city:
            institution_details.append(f"Cidade: {escape(city)}")

        locations.append({
            "id": location_id,
            "name": institution_menu_name,
            "institution_full_name": institution_name,
            "latitude": coordinates["latitude"],
            "longitude": coordinates["longitude"],
            "description": (
                '<div style="margin:8px 0;padding:10px 12px;border:1px solid #e2e8f0;'
                'border-radius:6px;background:#f8fafc">'
                '<div style="margin-bottom:4px;color:#475569;font-size:12px">'
                'Total de bolsistas da instituição</div>'
                f'<strong style="font-size:15px;color:#172554">{student_count} '
                f"{'bolsista' if student_count == 1 else 'bolsistas'}</strong></div>"
            ),
            "active": True,
            "overlayed_popup_content": "",
        })
        tags.append({
            "id": tag_id,
            "name": institution_menu_name,
            "institution_full_name": institution_name,
            "description": "<br>".join(institution_details),
            "color": tag_color("institution:" + institution_name),
            "active": True,
            "parent_menu": institution_menu_id,
            "related_locations": [location_id],
            "sidebar_content": "",
            "overlayed_popup_content": "",
        })

    institution_location_ids = {}
    for location in locations:
        institution_location_ids[location["institution_full_name"]] = location["id"]

    project_rows = {}
    for row in projects.to_dict("records"):
        project_code = text_value(row.get("cd_projeto"))
        project_name = text_value(row.get("nm_projeto"))
        project_label = project_label_for_name(project_name or project_code)
        code_digits = re.sub(r"\D", "", project_code)
        project_suffix = code_digits[-4:]
        project_key = (
            f"{project_suffix}|{normalized_text(project_label)}"
            if project_suffix
            else f"name|{normalized_text(project_label)}"
        )
        if not project_key:
            continue
        if project_key not in project_rows:
            project_rows[project_key] = {
                "code": project_code,
                "name": project_name,
                "label": project_label,
                "student_count": 0,
                "institutions": {},
            }
        institution_name = text_value(row.get("nm_instituicao_completo"))
        if not institution_name:
            institution_name = text_value(row.get("nm_instituicao"))
        student_count = int(row.get("qt_bolsistas") or 0)
        project_rows[project_key]["student_count"] += student_count
        institution_counts = project_rows[project_key]["institutions"]
        institution_counts[institution_name] = (
            institution_counts.get(institution_name, 0) + student_count
        )

    project_labels = {}
    for project_key, project in project_rows.items():
        project_labels[project_key] = project["label"]

    for location in locations:
        project_cards = []
        institution_project_rows = []
        for project_key in sorted(project_rows):
            project = project_rows[project_key]
            institution_counts = project["institutions"]
            institution_full_name = location.get("institution_full_name") or location["name"]
            current_count = institution_counts.get(institution_full_name)
            if current_count is None:
                continue

            institution_rows = []
            for institution_name, student_count in sorted(institution_counts.items()):
                if not institution_name:
                    continue
                student_label = "bolsista" if student_count == 1 else "bolsistas"
                row_background = (
                    "background:#eff6ff;" if institution_name == institution_full_name else ""
                )
                institution_rows.append(
                    f'<tr style="border-top:1px solid #e2e8f0;{row_background}">'
                    '<td style="padding:6px 8px 6px 0;vertical-align:top;text-align:left;'
                    f'overflow-wrap:anywhere">'
                    f'{escape(name_with_student_count(institution_name, student_count))}</td>'
                    f'<td style="padding:6px 0;text-align:right;white-space:nowrap;'
                    f'font-weight:600">{student_count} {student_label}</td></tr>'
                )

            current_label = "bolsista" if current_count == 1 else "bolsistas"
            project_card_label = name_with_student_count(
                project_labels[project_key], project["student_count"]
            )
            institution_project_rows.append(
                '<tr style="border-top:1px solid #e2e8f0">'
                '<td style="padding:6px 8px 6px 0;vertical-align:top;text-align:left;'
                f'overflow-wrap:anywhere">{escape(project_card_label)}</td>'
                f'<td style="padding:6px 0;text-align:right;white-space:nowrap;'
                f'font-weight:600">{current_count} {current_label}</td></tr>'
            )
            project_cards.append(
                '<details style="margin:8px 0 12px;border:1px solid #cbd5e1;'
                'border-radius:6px;overflow:hidden">'
                '<summary style="cursor:pointer;display:flex;align-items:center;'
                'justify-content:space-between;gap:12px;padding:10px 12px;'
                'background:#f1f5f9;color:#1e293b;text-align:left">'
                '<span style="display:flex;align-items:flex-start;gap:8px;'
                'flex:1 1 auto;min-width:0;text-align:left;letter-spacing:0;'
                'word-spacing:normal"><span aria-hidden="true" '
                'style="flex-shrink:0;color:#64748b;font-size:12px">&#9656;</span>'
                f'<span style="display:block;flex:1 1 auto;text-align:left;'
                f'font-weight:600;letter-spacing:0;word-spacing:normal;'
                f'overflow-wrap:anywhere">'
                f"{escape(project_card_label)}</span></span>"
                f'<span style="flex-shrink:0;padding:4px 8px;border-radius:12px;'
                f'background:#dbeafe;color:#1e40af;font-size:11px;text-align:center;'
                f'line-height:1.25"><span style="display:block">'
                f'{current_count} {current_label}</span>'
                '<span style="display:block">nesta instituição</span></span></summary>'
                '<div style="max-height:220px;overflow:auto;padding:0 10px 16px">'
                '<table style="width:100%;table-layout:fixed;border-collapse:collapse;'
                'font-size:12px;line-height:1.4">'
                '<thead><tr style="color:#64748b">'
                '<th style="width:68%;padding:7px 8px 7px 0;text-align:left">Instituição</th>'
                '<th style="width:32%;padding:7px 0;text-align:right">Bolsistas</th>'
                '</tr></thead><tbody>'
                + "".join(institution_rows)
                + "</tbody></table></div></details>"
            )

        if institution_project_rows:
            location["description"] += (
                '<details style="margin:8px 0 12px;border:1px solid #fed7aa;'
                'border-radius:6px;overflow:hidden">'
                '<summary style="cursor:pointer;padding:9px 10px;background:#fff7ed;'
                'color:#9a3412;font-weight:600">Projetos e bolsistas da instituição</summary>'
                '<div style="max-height:220px;overflow:auto;padding:0 10px 16px">'
                '<table style="width:100%;table-layout:fixed;border-collapse:collapse;'
                'font-size:12px;line-height:1.4">'
                '<thead><tr style="color:#64748b">'
                '<th style="width:68%;padding:7px 8px 7px 0;text-align:left">Projeto</th>'
                '<th style="width:32%;padding:7px 0;text-align:right">Bolsistas</th>'
                '</tr></thead><tbody>'
                + "".join(institution_project_rows)
                + "</tbody></table></div></details>"
            )
            location["description"] += (
                '<div style="margin:12px 0 4px;color:#334155;font-weight:600">'
                "Projetos:</div>"
            )
        location["description"] += "".join(project_cards)

    menus = [{
        "id": institution_menu_id,
        "name": "Instituições (nº de bolsistas)",
        "group": institution_menu_group_id,
        "hierarchy_level": 0,
        "active": True,
    }]

    menus.append({
        "id": project_menu_id,
        "name": "Projetos (nº de bolsistas)",
        "group": project_menu_group_id,
        "hierarchy_level": 0,
        "active": True,
    })

    next_project_tag_id = 3100000
    for project_key in sorted(project_rows):
        project = project_rows[project_key]
        project_label = name_with_student_count(
            project_labels[project_key], project["student_count"]
        )

        related_locations = []
        for institution_name in project["institutions"]:
            location_id = institution_location_ids.get(institution_name)
            if location_id is not None:
                related_locations.append(location_id)

        tags.append({
            "id": next_project_tag_id,
            "name": project_label,
            "description": f"Projeto: {escape(project_label)}<br>Bolsistas: {project['student_count']}",
            "color": tag_color("project:" + project_key),
            "active": True,
            "parent_menu": project_menu_id,
            "related_locations": list(dict.fromkeys(related_locations)),
            "sidebar_content": "",
            "overlayed_popup_content": "",
        })
        next_project_tag_id += 1

    payload = {
        "menugroups": [{
            "id": institution_menu_group_id,
            "name": "Bolsistas por Instituição",
            "simultaneous_context": False,
        }, {
            "id": project_menu_group_id,
            "name": "Bolsistas por Projeto",
            "simultaneous_context": False,
        }],
        "menus": menus,
        "locations": locations,
        "tags": tags,
        "tagRelationships": [],
    }

    cache.set(CACHE_KEY, payload, CACHE_TIMEOUT_SECONDS)
    return payload
