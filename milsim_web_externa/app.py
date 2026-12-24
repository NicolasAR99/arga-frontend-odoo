import base64
import calendar as pycal
import io
import json
import os
import re
import secrets
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import xmlrpc.client
from datetime import date, datetime, timedelta
from pathlib import Path
from dotenv import load_dotenv
from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_from_directory, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from security_vault import SecurityVault
from ia_engine.ia_params_dto import IaParamsDto
from ia_engine.ia_text_processor_use_case_wiring import IaTextProcessorUseCaseWiring

try:
    from pywebpush import webpush, WebPushException
    from py_vapid import Vapid02
    from cryptography.hazmat.primitives import serialization
    WEBPUSH_AVAILABLE = True
except Exception:
    WEBPUSH_AVAILABLE = False

try:
    from PIL import Image as PILImage
    PIL_AVAILABLE = True
except Exception:
    PIL_AVAILABLE = False

BASE_DIR = Path(__file__).resolve().parent
PUSH_DIR = BASE_DIR / "push_data"
PUSH_DIR.mkdir(exist_ok=True)
IMG_CACHE_DIR = PUSH_DIR / "img_cache"
IMG_CACHE_DIR.mkdir(exist_ok=True)

VAULT = SecurityVault(PUSH_DIR)
load_dotenv()
VAULT.load_encrypted_env()

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = VAULT.get_or_create_secret_key()
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

ODOO_URL = os.getenv("ODOO_URL", "").rstrip("/")
ODOO_DB = os.getenv("ODOO_DB", "")
ODOO_USER = os.getenv("ODOO_USER", "")
ODOO_API_KEY = os.getenv("ODOO_API_KEY", "")
VAPID_EMAIL = os.getenv("VAPID_EMAIL", "mailto:admin@clanarga.com.ar")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "").strip().rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "gemini-2.5-flash").strip()

STATE_LABELS = {
    "edition": "En edición",
    "confirm": "Confirmada",
    "completed": "Realizada",
}

MONTH_NAMES_ES = [
    "",
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
]

DAY_NAMES_ES = [
    "Lunes",
    "Martes",
    "Miércoles",
    "Jueves",
    "Viernes",
    "Sábado",
    "Domingo",
]

# Roles Principales de Combate contrastados exclusivamente contra personal ACTIVO
MAIN_ROLES_SPEC = [
    {"key": "ametrallador", "label": "AMETRALLADOR", "keywords": ["ametrallador"]},
    {"key": "medico", "label": "MÉDICO", "keywords": ["medico"]},
    {"key": "at", "label": "LANZADOR / AT", "keywords": ["lanzador", "antitanque"], "exact_words": ["at"]},
    {"key": "piloto", "label": "PILOTO", "keywords": ["piloto"]},
    {"key": "ingeniero", "label": "INGENIERO", "keywords": ["ingeniero"]},
    {"key": "granadero", "label": "GRANADERO", "keywords": ["granadero"]},
    {"key": "tirador", "label": "TIRADOR DESIGNADO", "keywords": ["tirador", "francotirador"]},
]

# Caché en memoria (stale-while-revalidate) + disco para imágenes
_CACHE = {}
_CACHE_LOCK = threading.Lock()
_REFRESHING_KEYS = set()
_IMG_CACHE = {}
_PUSH_LOCK = threading.Lock()
_ODOO_AUTH_LOCK = threading.Lock()
_ODOO_LOCAL = threading.local()
_ODOO_UID = None
_ODOO_UID_TS = 0.0

CACHE_TTL = 300          # 5 minutos (refresco silencioso en segundo plano al vencer)
SERVER_CACHE_TTL = 30    # 30 segundos para estado de servidores
IMG_CACHE_TTL = 86400    # 24 horas para imágenes (RAM + disco)
UID_CACHE_TTL = 3600     # 1 hora para sesión XML-RPC de servicio


def cached(key, fn, ttl=CACHE_TTL, force_refresh=False):
    now = time.time()
    entry = _CACHE.get(key)
    if not force_refresh and entry is not None:
        age = now - entry["ts"]
        if age < ttl:
            return entry["data"]
        # Stale-while-revalidate: devolver inmediato y refrescar en background
        with _CACHE_LOCK:
            already_refreshing = key in _REFRESHING_KEYS
            if not already_refreshing:
                _REFRESHING_KEYS.add(key)
        if not already_refreshing:
            def _bg_refresh():
                try:
                    fresh = fn()
                    _CACHE[key] = {"ts": time.time(), "data": fresh}
                except Exception:
                    pass
                finally:
                    with _CACHE_LOCK:
                        _REFRESHING_KEYS.discard(key)

            threading.Thread(target=_bg_refresh, daemon=True).start()
        return entry["data"]

    data = fn()
    _CACHE[key] = {"ts": time.time(), "data": data}
    return data


def _norm(text):
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.lower().strip()


def _matches_spec(text_norm, spec):
    if not text_norm:
        return False
    for kw in spec.get("keywords", []):
        if kw in text_norm:
            return True
    for word in spec.get("exact_words", []):
        if re.search(rf"\b{re.escape(word)}\b", text_norm):
            return True
    return False


def _clean_brief(text, max_len=240):
    if not text:
        return ""
    clean = re.sub(r"\s+", " ", str(text)).strip()
    if len(clean) <= max_len:
        return clean
    cut = clean[:max_len].rsplit(" ", 1)[0].rstrip(".,;:")
    return cut + "…"


def _detect_mime(raw):
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"GIF8"):
        return "image/gif"
    return "image/jpeg"


def _optimize_image_bytes(raw, mime, kind="mission"):
    """Reduce peso de imagen (WebP calidad 78, máx 900px) manteniendo nitidez visual."""
    if not PIL_AVAILABLE or mime == "image/gif":
        return raw, mime
    if len(raw) < 35_000 and mime == "image/webp":
        return raw, mime
    try:
        max_w = 256 if kind == "group" else 900
        quality = 82 if kind == "group" else 76
        with PILImage.open(io.BytesIO(raw)) as im:
            has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
            im = im.convert("RGBA" if has_alpha else "RGB")
            if im.width > max_w:
                ratio = max_w / float(im.width)
                new_h = max(1, int(im.height * ratio))
                im = im.resize((max_w, new_h), PILImage.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="WEBP", quality=quality, method=4)
            optimized = buf.getvalue()
            if optimized and len(optimized) < len(raw):
                return optimized, "image/webp"
    except Exception:
        pass
    return raw, mime


def _disk_cache_path(kind, rec_id):
    return IMG_CACHE_DIR / VAULT.hash_filename(kind, rec_id)


def _load_img_cache(kind, rec_id):
    now = time.time()
    entry = _IMG_CACHE.get((kind, rec_id))
    if entry and (now - entry["ts"]) < IMG_CACHE_TTL:
        return entry
    disk_path = _disk_cache_path(kind, rec_id)
    if disk_path.exists():
        try:
            age = now - disk_path.stat().st_mtime
            if age < IMG_CACHE_TTL:
                raw = disk_path.read_bytes()
                if raw:
                    entry = {"ts": now, "data": raw, "mime": _detect_mime(raw)}
                    _IMG_CACHE[(kind, rec_id)] = entry
                    return entry
        except Exception:
            pass
    return None


def _cache_image(kind, rec_id, b64_str):
    if not b64_str or not isinstance(b64_str, str):
        return False
    try:
        raw = base64.b64decode(b64_str)
    except Exception:
        return False
    if not raw:
        return False
    mime = _detect_mime(raw)
    raw, mime = _optimize_image_bytes(raw, mime, kind=kind)
    _IMG_CACHE[(kind, rec_id)] = {"ts": time.time(), "data": raw, "mime": mime}
    try:
        _disk_cache_path(kind, rec_id).write_bytes(raw)
    except Exception:
        pass
    return True


def _get_odoo_uid(force=False):
    global _ODOO_UID, _ODOO_UID_TS
    if not all([ODOO_URL, ODOO_DB, ODOO_USER, ODOO_API_KEY]):
        raise RuntimeError(
            "Faltan datos en el archivo .env (ODOO_URL, ODOO_DB, ODOO_USER, ODOO_API_KEY)."
        )
    now = time.time()
    if not force and _ODOO_UID and (now - _ODOO_UID_TS) < UID_CACHE_TTL:
        return _ODOO_UID
    with _ODOO_AUTH_LOCK:
        now = time.time()
        if not force and _ODOO_UID and (now - _ODOO_UID_TS) < UID_CACHE_TTL:
            return _ODOO_UID
        common = xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/common", allow_none=True)
        uid = common.authenticate(ODOO_DB, ODOO_USER, ODOO_API_KEY, {})
        if not uid:
            raise RuntimeError(
                "No se pudo autenticar en Odoo. Revisá ODOO_URL, ODOO_DB, ODOO_USER y ODOO_API_KEY en .env."
            )
        _ODOO_UID = uid
        _ODOO_UID_TS = now
        return uid


def _get_models_proxy():
    proxy = getattr(_ODOO_LOCAL, "models", None)
    if proxy is None:
        proxy = xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/object", allow_none=True)
        _ODOO_LOCAL.models = proxy
    return proxy


def execute_kw(model, method, args, kwargs=None):
    uid = _get_odoo_uid()
    models = _get_models_proxy()
    try:
        return models.execute_kw(ODOO_DB, uid, ODOO_API_KEY, model, method, args, kwargs or {})
    except Exception:
        # Reintentar una sola vez renovando conexión y UID
        _ODOO_LOCAL.models = None
        uid = _get_odoo_uid(force=True)
        models = _get_models_proxy()
        return models.execute_kw(ODOO_DB, uid, ODOO_API_KEY, model, method, args, kwargs or {})


def _ids_with_field(model, ids, field_name):
    """Consulta liviana (solo IDs, sin descargar Base64) para saber qué registros tienen imagen."""
    if not ids or not field_name:
        return set()
    try:
        found = execute_kw(model, "search", [[("id", "in", list(set(ids))), (field_name, "!=", False)]])
        return set(found or [])
    except Exception:
        return set()


# ---------------------------------------------------------------------------
# PERSONAL: ACTIVO vs RESERVA + ROLES PRINCIPALES
# ---------------------------------------------------------------------------
def get_roster_summary():
    def _fetch():
        members = execute_kw(
            "arga.player",
            "search_read",
            [[("is_member", "=", True)]],
            {
                "fields": [
                    "name",
                    "category_id",
                    "inactive_category",
                    "role_ids",
                    "role_parent_ids",
                ]
            },
        )

        roles_raw = execute_kw("arga.role", "search_read", [[]], {"fields": ["name"]})
        role_map = {r["id"]: _norm(r.get("name")) for r in roles_raw}

        variants_raw = execute_kw(
            "arga.role.variant", "search_read", [[]], {"fields": ["name", "role_id"]}
        )
        variant_map = {
            v["id"]: _norm(v.get("name")) + " " + _norm(v["role_id"][1] if v.get("role_id") else "")
            for v in variants_raw
        }

        active_players = []
        reserve_count = 0
        other_members_count = 0

        for p in members:
            cat_name = _norm(p["category_id"][1] if p.get("category_id") else "")
            if cat_name == "activo":
                active_players.append(p)
            elif "reserva" in cat_name:
                reserve_count += 1
            else:
                other_members_count += 1

        main_roles_counts = {spec["key"]: set() for spec in MAIN_ROLES_SPEC}

        for p in active_players:
            pid = p["id"]
            role_texts = []
            for rid in p.get("role_parent_ids") or []:
                if rid in role_map:
                    role_texts.append(role_map[rid])
            for vid in p.get("role_ids") or []:
                if vid in variant_map:
                    role_texts.append(variant_map[vid])

            all_role_blob = " | ".join(role_texts)
            for spec in MAIN_ROLES_SPEC:
                if _matches_spec(all_role_blob, spec):
                    main_roles_counts[spec["key"]].add(pid)

        main_roles = [
            {
                "key": spec["key"],
                "name": spec["label"],
                "count": len(main_roles_counts[spec["key"]]),
            }
            for spec in MAIN_ROLES_SPEC
        ]

        return {
            "active_count": len(active_players),
            "reserve_count": reserve_count,
            "other_count": other_members_count,
            "main_roles": main_roles,
        }

    return cached("roster_summary", _fetch)


# ---------------------------------------------------------------------------
# ESTRUCTURA / ORGANIGRAMA MILITAR (arga.group + arga.player + arga.rank)
# ---------------------------------------------------------------------------
def get_structure_tree():
    """Construye el organigrama militar jerárquico desde Odoo (arga.group type='militar'),
    con responsables, sub-responsables y personal asignado a cada pelotón y escuadra."""

    def _fetch():
        ranks_raw = execute_kw(
            "arga.rank",
            "search_read",
            [[]],
            {"fields": ["name", "short_code", "sequence"]},
        )
        rank_map = {
            r["id"]: {
                "name": r.get("name") or "",
                "code": r.get("short_code") or r.get("name") or "",
                "seq": r.get("sequence") or 0,
            }
            for r in ranks_raw
        }

        groups_raw = execute_kw(
            "arga.group",
            "search_read",
            [[("type", "=", "militar"), ("display_on_report", "=", True)]],
            {
                "fields": [
                    "name",
                    "full_name",
                    "sequence",
                    "parent_id",
                    "responsible_id",
                    "sub_responsible_id",
                    "is_platoon",
                    "is_squad",
                ],
                "order": "sequence asc, name asc",
            },
        )

        # Si no hubiera ninguno marcado con display_on_report, traemos todos los militares
        if not groups_raw:
            groups_raw = execute_kw(
                "arga.group",
                "search_read",
                [[("type", "=", "militar")]],
                {
                    "fields": [
                        "name",
                        "full_name",
                        "sequence",
                        "parent_id",
                        "responsible_id",
                        "sub_responsible_id",
                        "is_platoon",
                        "is_squad",
                    ],
                    "order": "sequence asc, name asc",
                },
            )

        players_raw = execute_kw(
            "arga.player",
            "search_read",
            [[("is_member", "=", True)]],
            {
                "fields": [
                    "name",
                    "group_id",
                    "rank_id",
                    "rank_sequence",
                    "category_id",
                    "inactive_category",
                ]
            },
        )

        def _classify_category(p):
            cat_raw = p["category_id"][1] if p.get("category_id") else ""
            cat_n = _norm(cat_raw)
            if cat_n == "activo":
                return "activo", "Activo"
            if "reserva" in cat_n:
                return "reserva", "Reserva"
            if "honorifico" in cat_n:
                return "honorifico", "Honorífico"
            return "otro", cat_raw or "Miembro"

        player_by_id = {}
        players_by_group = {}
        unassigned_active = []

        for p in players_raw:
            cat_key, cat_label = _classify_category(p)
            rid = p["rank_id"][0] if p.get("rank_id") else None
            rinfo = rank_map.get(rid, {"name": "", "code": "", "seq": p.get("rank_sequence") or 0})
            gid = p["group_id"][0] if p.get("group_id") else None

            p_obj = {
                "id": p["id"],
                "name": p.get("name") or "Sin nombre",
                "rank_name": rinfo["name"],
                "rank_code": rinfo["code"],
                "rank_seq": rinfo["seq"],
                "category_key": cat_key,
                "category_label": cat_label,
                "group_id": gid,
            }
            player_by_id[p["id"]] = p_obj

            # Incluimos en escuadras a Activos y Reserva (Honoríficos solo si tienen escuadra/cargo)
            if gid:
                players_by_group.setdefault(gid, []).append(p_obj)
            elif cat_key in ("activo", "reserva"):
                unassigned_active.append(p_obj)

        unassigned_active.sort(key=lambda x: (-x["rank_seq"], x["name"].lower()))

        group_logo_ids = _ids_with_field("arga.group", [g["id"] for g in groups_raw], "logo_128")

        nodes = {}
        for g in groups_raw:
            gid = g["id"]
            has_logo = gid in group_logo_ids

            resp_id = g["responsible_id"][0] if g.get("responsible_id") else None
            sub_id = g["sub_responsible_id"][0] if g.get("sub_responsible_id") else None
            resp = player_by_id.get(resp_id)
            sub_resp = player_by_id.get(sub_id)

            # Si el responsable no está en player_by_id (ej. categoría especial), mostramos su nombre igual
            if not resp and g.get("responsible_id"):
                resp = {
                    "id": resp_id,
                    "name": g["responsible_id"][1],
                    "rank_name": "",
                    "rank_code": "",
                    "rank_seq": 999,
                    "category_key": "activo",
                    "category_label": "Activo",
                }
            if not sub_resp and g.get("sub_responsible_id"):
                sub_resp = {
                    "id": sub_id,
                    "name": g["sub_responsible_id"][1],
                    "rank_name": "",
                    "rank_code": "",
                    "rank_seq": 998,
                    "category_key": "activo",
                    "category_label": "Activo",
                }

            leader_ids = {x for x in (resp_id, sub_id) if x}
            direct_members = [
                m for m in players_by_group.get(gid, []) if m["id"] not in leader_ids
            ]
            direct_members.sort(key=lambda x: (-x["rank_seq"], x["category_key"] != "activo", x["name"].lower()))

            if g.get("is_squad"):
                level = "squad"
                level_label = "ESCUADRA"
            elif g.get("is_platoon"):
                level = "platoon"
                level_label = "PELOTÓN"
            elif not g.get("parent_id"):
                level = "command"
                level_label = "COMANDO"
            else:
                level = "unit"
                level_label = "UNIDAD"

            all_direct = ([resp] if resp else []) + ([sub_resp] if sub_resp else []) + direct_members
            active_in_node = sum(1 for x in all_direct if x.get("category_key") == "activo")
            reserve_in_node = sum(1 for x in all_direct if x.get("category_key") == "reserva")

            nodes[gid] = {
                "id": gid,
                "name": g.get("name") or "Unidad",
                "full_name": g.get("full_name") or "",
                "sequence": g.get("sequence") or 10,
                "parent_id": g["parent_id"][0] if g.get("parent_id") else None,
                "level": level,
                "level_label": level_label,
                "is_disposicion": ("disposicion" in _norm(g.get("name") or ""))
                or ("disposicion" in _norm(g.get("full_name") or "")),
                "is_reserva_cy": (
                    "disposicion" not in _norm(g.get("name") or "")
                    and "disposicion" not in _norm(g.get("full_name") or "")
                    and (
                        "reserva" in _norm(g.get("name") or "")
                        or "reserva" in _norm(g.get("full_name") or "")
                    )
                    and (
                        "condor" in _norm(g.get("name") or "")
                        or "yaguar" in _norm(g.get("name") or "")
                        or "condor" in _norm(g.get("full_name") or "")
                        or "yaguar" in _norm(g.get("full_name") or "")
                    )
                ),
                "has_logo": has_logo,
                "logo_url": f"/media/group/{gid}" if has_logo else "",
                "responsible": resp,
                "sub_responsible": sub_resp,
                "members": direct_members,
                "direct_count": len(all_direct),
                "active_count": active_in_node,
                "reserve_count": reserve_in_node,
                "children": [],
            }

        roots = []
        for gid, node in nodes.items():
            pid = node["parent_id"]
            if pid and pid in nodes:
                nodes[pid]["children"].append(node)
            else:
                roots.append(node)

        def _org_sort_key(n):
            norm_name = _norm(n.get("name") or "")
            num_match = re.search(r"\d+", norm_name)
            num_val = int(num_match.group()) if num_match else 0
            if n.get("is_disposicion") or "disposicion" in norm_name:
                return (90, num_val, norm_name)
            if n.get("is_reserva_cy"):
                return (80, num_val, norm_name)
            if "condor" in norm_name:
                return (10, num_val, norm_name)
            if "fog" in norm_name:
                return (20, num_val, norm_name)
            if "yaguar" in norm_name:
                return (30, num_val, norm_name)
            return (50, n.get("sequence") or 10, norm_name)

        def _sort_and_tally(node):
            node["children"].sort(key=_org_sort_key)
            total = node["direct_count"]
            for ch in node["children"]:
                total += _sort_and_tally(ch)
            node["total_count"] = total
            return total

        roots.sort(key=_org_sort_key)
        for r in roots:
            _sort_and_tally(r)

        squad_count = sum(1 for n in nodes.values() if n["level"] == "squad")
        platoon_count = sum(1 for n in nodes.values() if n["level"] == "platoon")

        return {
            "roots": roots,
            "total_groups": len(nodes),
            "platoon_count": platoon_count,
            "squad_count": squad_count,
        }

    return cached("structure_tree", _fetch)


# ---------------------------------------------------------------------------
# MISIONES, ENTRENAMIENTOS (MARTES), CALENDARIO Y CAMPAÑAS
# ---------------------------------------------------------------------------
def _get_mission_type_groups():
    def _fetch():
        types = execute_kw(
            "arga.mission.type",
            "search_read",
            [[]],
            {"fields": ["name", "is_mission"]},
        )
        mission_ids = []
        training_ids = []
        for t in types:
            name_n = _norm(t.get("name"))
            if t.get("is_mission"):
                mission_ids.append(t["id"])
            elif "entrenamiento" in name_n or name_n.startswith("ent."):
                training_ids.append(t["id"])
        return {"mission_ids": mission_ids, "training_ids": training_ids}

    return cached("mission_type_groups", _fetch, ttl=300)


def _format_mission(m, report_counts, training_id_set=None, image_id_set=None):
    raw_date = m.get("date") or ""
    date_fmt = raw_date
    date_iso = ""
    day_name = ""
    if raw_date:
        try:
            dt = datetime.strptime(raw_date, "%Y-%m-%d")
            date_fmt = dt.strftime("%d/%m/%Y")
            date_iso = dt.strftime("%Y-%m-%dT21:00:00-03:00")
            day_name = DAY_NAMES_ES[dt.weekday()]
        except ValueError:
            pass

    rep_id = m["report_id"][0] if m.get("report_id") else None
    if image_id_set is not None:
        has_img = m["id"] in image_id_set
    else:
        img_b64 = m.get("image_512") or m.get("image_foro")
        has_img = _cache_image("mission", m["id"], img_b64) if img_b64 else False

    campaign_name = m["campaign_id"][1] if m.get("campaign_id") else ""
    type_id = m["type_id"][0] if m.get("type_id") else None
    type_name = m["type_id"][1] if m.get("type_id") else "Misión"
    world_name = m["world_id"][1] if m.get("world_id") else "Sin mapa"
    is_reforger = bool(m.get("is_reforger"))

    if training_id_set is None:
        training_id_set = set(_get_mission_type_groups().get("training_ids", []))
    is_training = (type_id in training_id_set) or ("entrenamiento" in _norm(type_name))

    short_desc = _clean_brief(m.get("short_description"), 220)
    brief_desc = (
        short_desc
        or _clean_brief(m.get("situation"), 250)
        or _clean_brief(m.get("storySituation"), 250)
        or f"{'Entrenamiento' if is_training else 'Misión'} en {world_name} ({'Arma Reforger' if is_reforger else 'Arma 3'})."
    )

    return {
        "id": m["id"],
        "mission_id": m["id"],
        "title": m.get("name") or "Sin título",
        "campaign": campaign_name or type_name,
        "has_campaign": bool(campaign_name),
        "type": type_name,
        "is_training": is_training,
        "world": world_name,
        "game": "Arma Reforger" if is_reforger else "Arma 3",
        "short_description": short_desc,
        "brief_description": brief_desc,
        "editors": m.get("editor_tags") or "",
        "date_raw": raw_date,
        "date": date_fmt,
        "day_name": day_name,
        "date_iso": date_iso,
        "filled": report_counts.get(rep_id, 0),
        "total": m.get("slots") or 50,
        "state": m.get("state") or "",
        "status": STATE_LABELS.get(m.get("state"), m.get("state") or ""),
        "url": m.get("forum_view_post_url") or "",
        "has_image": has_img,
        "image_url": f"/media/mission/{m['id']}" if has_img else "",
    }


def _fetch_report_counts(missions):
    report_ids = list({m["report_id"][0] for m in missions if m.get("report_id")})
    if not report_ids:
        return {}
    reports = execute_kw("arga.report", "read", [report_ids], {"fields": ["player_count"]})
    return {r["id"]: r.get("player_count", 0) for r in reports}


MISSION_FIELDS = [
    "name",
    "campaign_id",
    "type_id",
    "world_id",
    "is_reforger",
    "short_description",
    "situation",
    "storySituation",
    "editor_tags",
    "date",
    "slots",
    "state",
    "report_id",
    "forum_view_post_url",
]


def get_upcoming_missions(limit=30):
    today_str = date.today().isoformat()

    def _fetch():
        training_set = set(_get_mission_type_groups().get("training_ids", []))
        domain = [
            ("state", "=", "confirm"),
            ("date", ">=", today_str),
            ("image_512", "!=", False),
        ]
        missions = execute_kw(
            "arga.mission",
            "search_read",
            [domain],
            {"fields": MISSION_FIELDS, "order": "date asc, id asc", "limit": limit * 2},
        )
        report_counts = _fetch_report_counts(missions)
        img_ids = {m["id"] for m in missions}
        rows = []
        for m in missions:
            item = _format_mission(m, report_counts, training_set, image_id_set=img_ids)
            if item["state"] == "confirm" and item["has_image"]:
                rows.append(item)
            if len(rows) >= limit:
                break
        return rows

    return cached(f"upcoming_{today_str}_{limit}", _fetch)


def get_past_missions(limit=24):
    def _fetch():
        groups = _get_mission_type_groups()
        training_set = set(groups.get("training_ids", []))
        domain = [("state", "=", "completed")]
        if groups["mission_ids"]:
            domain.append(("type_id", "in", groups["mission_ids"]))
        missions = execute_kw(
            "arga.mission",
            "search_read",
            [domain],
            {"fields": MISSION_FIELDS, "order": "date desc, id desc", "limit": limit},
        )
        report_counts = _fetch_report_counts(missions)
        img_ids = _ids_with_field("arga.mission", [m["id"] for m in missions], "image_512")
        return [_format_mission(m, report_counts, training_set, image_id_set=img_ids) for m in missions]

    return cached(f"past_{limit}", _fetch)


def get_tuesday_trainings(limit=None):
    def _fetch():
        groups = _get_mission_type_groups()
        training_ids = groups["training_ids"]
        training_set = set(training_ids)
        if not training_ids:
            return []

        items = []
        seen_mission_ids = set()

        reports = execute_kw(
            "arga.report",
            "search_read",
            [[("state", "=", "co"), ("mission_type_id", "in", training_ids), ("date", "!=", False)]],
            {
                "fields": [
                    "name",
                    "date",
                    "player_count",
                    "mission_type_id",
                    "mission_id",
                    "server_id",
                ],
                "order": "date desc, id desc",
            },
        )

        tuesday_reports = []
        linked_mids = []
        for r in reports:
            raw_dt = r.get("date")
            if not raw_dt:
                continue
            try:
                dt_utc = datetime.strptime(raw_dt[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            dt_ar = dt_utc - timedelta(hours=3)
            if dt_ar.weekday() != 1:
                continue
            tuesday_reports.append((r, dt_ar))
            if r.get("mission_id"):
                linked_mids.append(r["mission_id"][0])

        mission_lookup = {}
        if linked_mids:
            m_recs = execute_kw(
                "arga.mission",
                "read",
                [list(set(linked_mids))],
                {
                    "fields": [
                        "world_id",
                        "is_reforger",
                        "forum_view_post_url",
                        "short_description",
                        "situation",
                        "editor_tags",
                    ]
                },
            )
            tr_img_ids = _ids_with_field("arga.mission", [mr["id"] for mr in m_recs], "image_512")
            for mr in m_recs:
                has_img = mr["id"] in tr_img_ids
                mission_lookup[mr["id"]] = {
                    "world": mr["world_id"][1] if mr.get("world_id") else "",
                    "is_reforger": bool(mr.get("is_reforger")),
                    "url": mr.get("forum_view_post_url") or "",
                    "short_description": _clean_brief(mr.get("short_description"), 220),
                    "situation": _clean_brief(mr.get("situation"), 250),
                    "editors": mr.get("editor_tags") or "",
                    "has_image": has_img,
                    "image_url": f"/media/mission/{mr['id']}" if has_img else "",
                }

        for r, dt_ar in tuesday_reports:
            mid = r["mission_id"][0] if r.get("mission_id") else None
            if mid:
                seen_mission_ids.add(mid)
            m_extra = mission_lookup.get(mid, {})
            type_name = r["mission_type_id"][1] if r.get("mission_type_id") else "Entrenamiento"
            is_reforger = m_extra.get("is_reforger") or ("reforger" in _norm(type_name))
            world = m_extra.get("world") or (r["server_id"][1] if r.get("server_id") else "Campo de entrenamiento")
            game = "Arma Reforger" if is_reforger else "Arma 3"
            brief = (
                m_extra.get("short_description")
                or m_extra.get("situation")
                or f"Entrenamiento de día martes en {world} ({game})."
            )
            items.append(
                {
                    "id": f"rep-{r['id']}",
                    "mission_id": mid,
                    "title": r.get("name") or type_name,
                    "campaign": type_name,
                    "type": type_name,
                    "is_training": True,
                    "world": world,
                    "game": game,
                    "short_description": m_extra.get("short_description") or "",
                    "brief_description": brief,
                    "editors": m_extra.get("editors") or "",
                    "date_raw": dt_ar.strftime("%Y-%m-%d"),
                    "date": dt_ar.strftime("%d/%m/%Y"),
                    "day_name": "Martes",
                    "date_iso": "",
                    "filled": r.get("player_count") or 0,
                    "total": r.get("player_count") or 0,
                    "state": "completed",
                    "status": "Realizado",
                    "url": m_extra.get("url") or "",
                    "has_image": m_extra.get("has_image", False),
                    "image_url": m_extra.get("image_url", ""),
                }
            )

        missions = execute_kw(
            "arga.mission",
            "search_read",
            [[("state", "=", "completed"), ("type_id", "in", training_ids), ("date", "!=", False)]],
            {"fields": MISSION_FIELDS, "order": "date desc, id desc"},
        )
        rep_counts = _fetch_report_counts(missions)
        m2_img_ids = _ids_with_field("arga.mission", [m["id"] for m in missions], "image_512")
        for m in missions:
            if m["id"] in seen_mission_ids:
                continue
            raw_d = m.get("date") or ""
            try:
                dt = datetime.strptime(raw_d, "%Y-%m-%d")
            except ValueError:
                continue
            if dt.weekday() != 1:
                continue
            fmt = _format_mission(m, rep_counts, training_set, image_id_set=m2_img_ids)
            fmt["id"] = f"mis-{m['id']}"
            fmt["status"] = "Realizado"
            fmt["is_training"] = True
            items.append(fmt)

        items.sort(key=lambda x: x["date_raw"], reverse=True)
        return items

    all_items = cached("tuesday_trainings", _fetch)
    return all_items[:limit] if limit else all_items


def get_spotlight_activity():
    today = date.today()
    limit_date = today + timedelta(days=14)
    today_iso = today.isoformat()
    limit_iso = limit_date.isoformat()

    def _fetch():
        upcoming = get_upcoming_missions(30)
        within_14 = [m for m in upcoming if today_iso <= m["date_raw"] <= limit_iso]

        if within_14:
            primary = dict(within_14[0])
            dt_ev = datetime.strptime(primary["date_raw"], "%Y-%m-%d").date()
            days_until = (dt_ev - today).days

            if days_until == 0:
                urgency_badge = "HOY"
                urgency_level = "today"
            elif days_until == 1:
                urgency_badge = "MAÑANA"
                urgency_level = "tomorrow"
            else:
                urgency_badge = f"EN {days_until} DÍAS"
                urgency_level = "soon"

            tomorrow_iso = (today + timedelta(days=1)).isoformat()
            also_soon = [m for m in within_14[1:] if m["date_raw"] <= tomorrow_iso][:2]

            return {
                "item": primary,
                "is_placeholder": False,
                "days_until": days_until,
                "urgency_badge": urgency_badge,
                "urgency_level": urgency_level,
                "kind_label": "ENTRENAMIENTO CONFIRMADO" if primary.get("is_training") else "MISIÓN CONFIRMADA",
                "placeholder_note": "",
                "also_soon": also_soon,
            }

        candidates = []
        past_m = get_past_missions(1)
        if past_m:
            candidates.append(past_m[0])
        past_t = get_tuesday_trainings(1)
        if past_t:
            candidates.append(past_t[0])

        if not candidates:
            any_m = execute_kw(
                "arga.mission",
                "search_read",
                [[("state", "=", "completed")]],
                {"fields": MISSION_FIELDS, "order": "date desc, id desc", "limit": 1},
            )
            if any_m:
                rc = _fetch_report_counts(any_m)
                fb_img = _ids_with_field("arga.mission", [any_m[0]["id"]], "image_512")
                candidates.append(_format_mission(any_m[0], rc, image_id_set=fb_img))

        if candidates:
            candidates.sort(key=lambda x: x.get("date_raw") or "", reverse=True)
            latest = dict(candidates[0])
            is_tr = bool(latest.get("is_training"))
            return {
                "item": latest,
                "is_placeholder": True,
                "days_until": None,
                "urgency_badge": "ÚLTIMO ENTRENAMIENTO" if is_tr else "ÚLTIMA MISIÓN REALIZADA",
                "urgency_level": "placeholder",
                "kind_label": "ENTRENAMIENTO" if is_tr else "MISIÓN",
                "placeholder_note": "",
                "also_soon": [],
            }

        return {
            "item": None,
            "is_placeholder": True,
            "days_until": None,
            "urgency_badge": "SIN ACTIVIDAD PRÓXIMA",
            "urgency_level": "placeholder",
            "kind_label": "CLAN ARGA",
            "placeholder_note": "No hay misiones ni entrenamientos registrados en este momento.",
            "also_soon": [],
        }

    return cached(f"spotlight_{today_iso}", _fetch)


def get_calendar_missions(year, month):
    today_str = date.today().isoformat()
    last_day = pycal.monthrange(year, month)[1]
    start_str = f"{year:04d}-{month:02d}-01"
    end_str = f"{year:04d}-{month:02d}-{last_day:02d}"

    def _fetch():
        training_set = set(_get_mission_type_groups().get("training_ids", []))
        domain = [
            ("date", ">=", start_str),
            ("date", "<=", end_str),
            ("state", "in", ["confirm", "completed"]),
        ]
        missions = execute_kw(
            "arga.mission",
            "search_read",
            [domain],
            {"fields": MISSION_FIELDS, "order": "date asc, id asc"},
        )
        report_counts = _fetch_report_counts(missions)
        cal_img_ids = _ids_with_field("arga.mission", [m["id"] for m in missions], "image_512")
        valid = []
        for m in missions:
            item = _format_mission(m, report_counts, training_set, image_id_set=cal_img_ids)
            is_future = item["date_raw"] >= today_str
            if is_future:
                if item["state"] != "confirm" or not item["has_image"]:
                    continue
            else:
                if item["state"] != "completed" and not (
                    item["state"] == "confirm" and item["has_image"]
                ):
                    continue
            valid.append(item)
        return valid

    return cached(f"cal_{year}_{month}_{today_str}", _fetch)


def _extract_youtube_id(url_str):
    if not url_str or not isinstance(url_str, str):
        return ""
    m = re.search(
        r"(?:youtube\.com/(?:watch\?v=|embed/|shorts/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})",
        url_str,
    )
    return m.group(1) if m else ""


def _get_mission_youtube_fields():
    """Detecta dinámicamente en arga.mission el campo de imagen YouTube (binario o URL)."""

    def _fetch():
        binary_candidates = []
        url_candidates = []
        try:
            fmeta = execute_kw("arga.mission", "fields_get", [], {"attributes": ["type", "string"]})
            for fname, info in fmeta.items():
                fn_low = fname.lower()
                lbl_low = _norm(info.get("string") or "")
                ftype = info.get("type") or ""
                is_yt = ("youtube" in fn_low) or ("youtube" in lbl_low) or ("_yt" in fn_low) or fn_low.startswith("yt_")
                if not is_yt:
                    continue
                if ftype == "binary":
                    # Priorizar variantes optimizadas (_512 / _1024) o imagen base
                    prio = 0 if "512" in fn_low else (1 if "1024" in fn_low else 2)
                    binary_candidates.append((prio, fname))
                elif ftype in ("char", "text"):
                    url_candidates.append(fname)
        except Exception:
            pass

        binary_candidates.sort(key=lambda x: (x[0], x[1]))
        return {
            "binary_field": binary_candidates[0][1] if binary_candidates else "",
            "url_fields": url_candidates,
        }

    return cached("mission_youtube_fields", _fetch, ttl=3600)


def get_campaigns(limit=12):
    def _fetch():
        campaigns = execute_kw(
            "arga.campaign",
            "search_read",
            [[]],
            {
                "fields": ["name", "type_id", "mission_count", "forum_publication_url"],
                "order": "create_date desc",
                "limit": limit,
            },
        )
        campaign_ids = [c["id"] for c in campaigns]
        yt_meta = _get_mission_youtube_fields()
        yt_bin_field = yt_meta["binary_field"]
        yt_url_fields = yt_meta["url_fields"]

        # Traemos las misiones de cada campaña (sin Base64!) ordenadas desde la primera subida
        gallery_by_campaign = {}
        fallback_by_campaign = {}
        if campaign_ids:
            try:
                read_fields = ["name", "campaign_id", "date", "create_date"] + yt_url_fields
                camp_missions = execute_kw(
                    "arga.mission",
                    "search_read",
                    [[("campaign_id", "in", campaign_ids)]],
                    {
                        "fields": read_fields,
                        "order": "create_date asc, date asc, id asc",
                    },
                )
                all_mids = [m["id"] for m in camp_missions]
                yt_img_ids = _ids_with_field("arga.mission", all_mids, yt_bin_field) if yt_bin_field else set()
                std_img_ids = _ids_with_field("arga.mission", all_mids, "image_512")

                for m in camp_missions:
                    cid = m["campaign_id"][0] if m.get("campaign_id") else None
                    if not cid:
                        continue
                    mid = m["id"]
                    m_title = m.get("name") or ""

                    # 1. Prioridad absoluta: imagen de YouTube de la misión
                    yt_url = ""
                    if mid in yt_img_ids:
                        yt_url = f"/media/mission-yt/{mid}"
                    elif yt_url_fields:
                        for uf in yt_url_fields:
                            vid = _extract_youtube_id(m.get(uf))
                            if vid:
                                yt_url = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                                break

                    if yt_url:
                        bucket = gallery_by_campaign.setdefault(cid, [])
                        if len(bucket) < 16:
                            bucket.append({"url": yt_url, "title": m_title})
                    elif mid in std_img_ids:
                        fb = fallback_by_campaign.setdefault(cid, [])
                        if len(fb) < 16:
                            fb.append({"url": f"/media/mission/{mid}", "title": m_title})
            except Exception:
                pass

        camp_own_img_ids = _ids_with_field("arga.campaign", campaign_ids, "image_512")

        rows = []
        for c in campaigns:
            cid = c["id"]
            gallery = gallery_by_campaign.get(cid) or fallback_by_campaign.get(cid) or []
            if gallery:
                primary_url = gallery[0]["url"]
                has_img = True
            elif cid in camp_own_img_ids:
                has_img = True
                primary_url = f"/media/campaign/{cid}"
                gallery = [{"url": primary_url, "title": c.get("name") or ""}]
            else:
                has_img = False
                primary_url = ""

            rows.append(
                {
                    "id": cid,
                    "name": c.get("name") or "Campaña",
                    "type": c["type_id"][1] if c.get("type_id") else "Campaña",
                    "mission_count": c.get("mission_count") or 0,
                    "url": c.get("forum_publication_url") or "",
                    "has_image": has_img,
                    "image_url": primary_url,
                    "gallery": gallery,
                }
            )
        return rows

    return cached(f"campaigns_{limit}", _fetch)


def get_metrics():
    def _fetch():
        roster = get_roster_summary()
        groups = _get_mission_type_groups()
        m_domain = [("state", "=", "completed")]
        if groups["mission_ids"]:
            m_domain.append(("type_id", "in", groups["mission_ids"]))
        total_missions = execute_kw("arga.mission", "search_count", [m_domain])
        total_trainings = len(get_tuesday_trainings())

        return [
            {"label": "Miembros activos", "value": roster["active_count"], "accent": "celeste"},
            {"label": "En reserva", "value": roster["reserve_count"], "accent": "celeste"},
            {"label": "Misiones realizadas", "value": total_missions, "accent": "celeste"},
            {"label": "Entrenamientos realizados", "value": total_trainings, "accent": "sol"},
        ]

    return cached("metrics", _fetch)


# ---------------------------------------------------------------------------
# ESTADO DE SERVIDORES (SOLO ENCENDIDOS)
# ---------------------------------------------------------------------------
def get_servers_status(force_refresh=False):
    def _fetch():
        arma3_online = []
        reforger_online = []

        try:
            ref_recs = execute_kw(
                "arga.server_reforger",
                "search_read",
                [[("pid", "!=", 0)]],
                {
                    "fields": [
                        "game_name",
                        "type",
                        "pid",
                        "publicPort",
                        "game_maxPlayers",
                        "game_scenarioId",
                        "mission_id",
                        "is_persistent_mission",
                    ],
                    "order": "type asc, id desc",
                },
            )

            linked_mids = [r["mission_id"][0] for r in ref_recs if r.get("mission_id")]
            mission_worlds = {}
            if linked_mids:
                m_recs = execute_kw(
                    "arga.mission",
                    "read",
                    [list(set(linked_mids))],
                    {"fields": ["name", "world_id"]},
                )
                for mr in m_recs:
                    mission_worlds[mr["id"]] = {
                        "name": mr.get("name") or "",
                        "world": mr["world_id"][1] if mr.get("world_id") else "",
                    }

            running_ids = [r["id"] for r in ref_recs]
            player_counts = {}
            if running_ids:
                try:
                    pc_recs = execute_kw(
                        "arga.server_reforger",
                        "read",
                        [running_ids],
                        {"fields": ["player_count"]},
                    )
                    player_counts = {x["id"]: x.get("player_count", 0) for x in pc_recs}
                except Exception:
                    pass

            for r in ref_recs:
                scenario = r["game_scenarioId"][1] if r.get("game_scenarioId") else "Sin escenario"
                mid = r["mission_id"][0] if r.get("mission_id") else None
                m_info = mission_worlds.get(mid, {})
                world = m_info.get("world") or ""

                reforger_online.append(
                    {
                        "id": r["id"],
                        "name": r.get("game_name") or "Servidor Reforger",
                        "game": "Arma Reforger",
                        "type": (r.get("type") or "reforger").upper(),
                        "is_on": True,
                        "status": "ON",
                        "scenario": scenario,
                        "map_name": world or scenario,
                        "mission_name": m_info.get("name") or "",
                        "port": r.get("publicPort") or "",
                        "players": player_counts.get(r["id"], 0),
                        "max_players": r.get("game_maxPlayers") or 64,
                    }
                )
        except Exception:
            pass

        try:
            a3_recs = execute_kw(
                "arga.server",
                "search_read",
                [[("active", "=", True)]],
                {"fields": ["name", "type", "id_arma", "is_launching"], "order": "type asc, name asc"},
            )

            for s in a3_recs:
                sid = s["id"]
                is_on = False
                try:
                    st = execute_kw("arga.server", "read", [[sid]], {"fields": ["is_running"]})
                    is_on = bool(st and st[0].get("is_running"))
                except Exception:
                    is_on = False

                if not is_on:
                    continue

                scenario_name = "Sin escenario registrado"
                map_name = "Arma 3"
                try:
                    last_rep = execute_kw(
                        "arga.report",
                        "search_read",
                        [[("server_id", "=", sid)]],
                        {"fields": ["name", "mission_id"], "order": "date desc", "limit": 1},
                    )
                    if last_rep:
                        scenario_name = last_rep[0].get("name") or scenario_name
                        if last_rep[0].get("mission_id"):
                            m_rec = execute_kw(
                                "arga.mission",
                                "read",
                                [[last_rep[0]["mission_id"][0]]],
                                {"fields": ["world_id", "name"]},
                            )
                            if m_rec and m_rec[0].get("world_id"):
                                map_name = m_rec[0]["world_id"][1]
                except Exception:
                    pass

                arma3_online.append(
                    {
                        "id": sid,
                        "name": s.get("name") or "Servidor Arma 3",
                        "game": "Arma 3",
                        "type": "OFICIAL" if s.get("type") == "oficial" else "TEST",
                        "is_on": True,
                        "status": "ON",
                        "scenario": scenario_name,
                        "map_name": map_name,
                        "mission_name": scenario_name,
                    }
                )
        except Exception:
            pass

        return {
            "arma3": arma3_online,
            "reforger": reforger_online,
            "checked_at": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
            "online_total": len(arma3_online) + len(reforger_online),
        }

    return cached("servers_status", _fetch, ttl=SERVER_CACHE_TTL, force_refresh=force_refresh)


# ---------------------------------------------------------------------------
# PWA + NOTIFICACIONES PUSH (MISIÓN HOY / MAÑANA)
# ---------------------------------------------------------------------------
def _get_or_create_vapid():
    if not WEBPUSH_AVAILABLE:
        return None
    with _PUSH_LOCK:
        data = VAULT.load_json("vapid.enc", None, legacy_plain_name="vapid.json")
        if data and data.get("public_key") and data.get("private_pem"):
            return data

        v = Vapid02()
        v.generate_keys()
        priv_pem = v.private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        pub_raw = v.public_key.public_bytes(
            encoding=serialization.Encoding.X962,
            format=serialization.PublicFormat.UncompressedPoint,
        )
        pub_b64 = base64.urlsafe_b64encode(pub_raw).rstrip(b"=").decode("utf-8")
        data = {"public_key": pub_b64, "private_pem": priv_pem}
        VAULT.save_json("vapid.enc", data, legacy_plain_name="vapid.json")
        return data


def _send_push_to_all(payload_dict):
    vapid = _get_or_create_vapid()
    if not vapid:
        return 0
    with _PUSH_LOCK:
        subs = VAULT.load_json("subscriptions.enc", [], legacy_plain_name="subscriptions.json")
    if not subs:
        return 0

    sent = 0
    alive_subs = []
    payload_str = json.dumps(payload_dict, ensure_ascii=False)

    for sub in subs:
        try:
            webpush(
                subscription_info=sub,
                data=payload_str,
                vapid_private_key=vapid["private_pem"],
                vapid_claims={"sub": VAPID_EMAIL},
                ttl=3600,
            )
            sent += 1
            alive_subs.append(sub)
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status not in (404, 410):
                alive_subs.append(sub)
        except Exception:
            alive_subs.append(sub)

    if len(alive_subs) != len(subs):
        with _PUSH_LOCK:
            VAULT.save_json("subscriptions.enc", alive_subs, legacy_plain_name="subscriptions.json")
    return sent


def get_imminent_missions():
    today = date.today()
    tomorrow = today + timedelta(days=1)
    today_iso = today.isoformat()
    tomorrow_iso = tomorrow.isoformat()

    alerts = []
    for m in get_upcoming_missions(20):
        if m["date_raw"] == today_iso:
            alerts.append({"when": "hoy", "mission": m})
        elif m["date_raw"] == tomorrow_iso:
            alerts.append({"when": "manana", "mission": m})
    return alerts


def check_and_notify_missions():
    if not WEBPUSH_AVAILABLE:
        return 0
    try:
        imminent = get_imminent_missions()
    except Exception:
        return 0

    with _PUSH_LOCK:
        sent_log = VAULT.load_json("sent_log.enc", {}, legacy_plain_name="sent_log.json")

    total_sent = 0
    for item in imminent:
        when = item["when"]
        m = item["mission"]
        key = f"{m['id']}_{m['date_raw']}_{when}"
        if key in sent_log:
            continue

        prefix = "¡Misión HOY!" if when == "hoy" else "Misión confirmada MAÑANA"
        payload = {
            "title": f"{prefix}: {m['title']}",
            "body": f"{m['date']} · Mapa: {m['world']} ({m['game']})",
            "url": m["url"] or "/unidad",
            "tag": key,
        }
        count = _send_push_to_all(payload)
        if count > 0:
            sent_log[key] = datetime.now().isoformat()
            total_sent += count

    if total_sent > 0:
        with _PUSH_LOCK:
            VAULT.save_json("sent_log.enc", sent_log, legacy_plain_name="sent_log.json")
    return total_sent


def _start_push_scheduler():
    def _loop():
        time.sleep(15)
        while True:
            try:
                check_and_notify_missions()
            except Exception:
                pass
            time.sleep(1800)

    t = threading.Thread(target=_loop, daemon=True)
    t.start()


# ---------------------------------------------------------------------------
# RUTAS PWA & MEDIA
# ---------------------------------------------------------------------------
@app.route("/manifest.webmanifest")
def pwa_manifest():
    manifest = {
        "name": "Clan ArgA — Simulación Táctica",
        "short_name": "Clan ArgA",
        "description": "Misiones de hoy y mañana, estructura militar, entrenamientos, calendario y servidores de Clan ArgA.",
        "start_url": "/unidad",
        "scope": "/",
        "display": "standalone",
        "background_color": "#060a10",
        "theme_color": "#060a10",
        "lang": "es-AR",
        "icons": [
            {"src": "/static/img/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/static/img/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
    }
    return Response(json.dumps(manifest, ensure_ascii=False), mimetype="application/manifest+json")


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(str(BASE_DIR / "static" / "js"), "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/media/<kind>/<int:rec_id>")
def serve_media(kind, rec_id):
    if kind not in ("mission", "mission-yt", "campaign", "group"):
        abort(404)
    entry = _load_img_cache(kind, rec_id)
    if not entry:
        if kind == "mission":
            model, fields_to_try = "arga.mission", ["image_512"]
        elif kind == "mission-yt":
            yt_field = _get_mission_youtube_fields().get("binary_field")
            model = "arga.mission"
            fields_to_try = [f for f in (yt_field, "image_512") if f]
        elif kind == "campaign":
            model, fields_to_try = "arga.campaign", ["image_512"]
        else:
            model, fields_to_try = "arga.group", ["logo_128"]
        try:
            recs = execute_kw(model, "read", [[rec_id]], {"fields": fields_to_try})
            if recs:
                b64_val = next((recs[0].get(f) for f in fields_to_try if recs[0].get(f)), None)
                if b64_val and _cache_image(kind, rec_id, b64_val):
                    entry = _IMG_CACHE.get((kind, rec_id))
        except Exception:
            entry = None
    if not entry:
        abort(404)
    resp = Response(entry["data"], mimetype=entry["mime"])
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


# ---------------------------------------------------------------------------
# RUTAS WEB
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# AUTENTICACIÓN DIRECTA CONTRA ODOO + FONDO ROTATIVO (ÚLTIMAS 10 MISIONES)
# ---------------------------------------------------------------------------
def authenticate_odoo_user(username, password):
    """Valida usuario y contraseña directamente contra Odoo vía XML-RPC.
    Devuelve dict con uid y display_name si es válido, o None si falla."""
    if not ODOO_URL or not ODOO_DB:
        raise RuntimeError("Faltan ODOO_URL u ODOO_DB en el archivo .env.")
    username = (username or "").strip()
    password = password or ""
    if not username or not password:
        return None

    common = xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/common", allow_none=True)
    uid = common.authenticate(ODOO_DB, username, password, {})
    if not uid or not isinstance(uid, int):
        return None

    display_name = username
    try:
        models = xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/object", allow_none=True)
        user_recs = models.execute_kw(
            ODOO_DB, uid, password, "res.users", "read", [[uid]], {"fields": ["name", "login"]}
        )
        if user_recs and user_recs[0].get("name"):
            display_name = user_recs[0]["name"]
    except Exception:
        pass

    return {"uid": uid, "login": username, "name": display_name}


def get_login_backdrop_missions(limit=10):
    """Obtiene las últimas 10 misiones con imagen de portada para el fondo rotativo del login."""

    def _fetch():
        try:
            missions = execute_kw(
                "arga.mission",
                "search_read",
                [[("image_512", "!=", False)]],
                {
                    "fields": ["name", "world_id", "date", "type_id", "is_reforger"],
                    "order": "date desc, id desc",
                    "limit": limit,
                },
            )
            slides = []
            for m in missions:
                raw_date = m.get("date") or ""
                date_fmt = raw_date
                if raw_date:
                    try:
                        date_fmt = datetime.strptime(raw_date, "%Y-%m-%d").strftime("%d/%m/%Y")
                    except ValueError:
                        pass
                slides.append(
                    {
                        "id": m["id"],
                        "title": m.get("name") or "Misión Clan ArgA",
                        "world": m["world_id"][1] if m.get("world_id") else "Teatro de Operaciones",
                        "type": m["type_id"][1] if m.get("type_id") else "Misión",
                        "game": "Arma Reforger" if m.get("is_reforger") else "Arma 3",
                        "date": date_fmt,
                        "image_url": f"/media/mission/{m['id']}",
                    }
                )
                if len(slides) >= limit:
                    break
            return slides
        except Exception:
            return []

    return cached(f"login_backdrop_{limit}", _fetch, ttl=300)


@app.after_request
def apply_security_headers(response):
    """Cabeceras de seguridad estrictas + cookie segura bajo HTTPS."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    if request.is_secure or request.headers.get("X-Forwarded-Proto") == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if not request.path.startswith(("/static/", "/media/")):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        response.headers["Pragma"] = "no-cache"
    return response


@app.before_request
def require_odoo_login():
    """Controla acceso de miembros y modo invitado con aislamiento estricto."""
    if request.is_secure or request.headers.get("X-Forwarded-Proto") == "https":
        app.config["SESSION_COOKIE_SECURE"] = True

    public_endpoints = {
        "login_view",
        "guest_login",
        "logout_view",
        "static",
        "pwa_manifest",
        "service_worker",
    }
    endpoint = request.endpoint or ""
    if endpoint in public_endpoints:
        return None

    # Permitir servir imágenes de misiones para el fondo de /login y el spotlight
    if endpoint == "serve_media" and request.view_args and request.view_args.get("kind") == "mission":
        return None

    # Miembro autenticado: acceso completo
    if session.get("odoo_uid"):
        return None

    # Modo invitado: SOLO portada de misión destacada + notificaciones + resumen IA de esa misión
    if session.get("is_guest"):
        guest_allowed = {
            "root",
            "home",
            "api_push_key",
            "api_push_subscribe",
            "api_push_unsubscribe",
            "api_push_test",
        }
        if endpoint in guest_allowed:
            return None
        if endpoint == "api_briefing_summary":
            sp = get_spotlight_activity().get("item")
            allowed_mid = sp.get("mission_id") if sp else None
            req_mid = request.view_args.get("mission_id") if request.view_args else None
            if allowed_mid and req_mid == allowed_mid:
                return None
            return jsonify({"ok": False, "error": "Acceso restringido en modo invitado"}), 403
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "Acceso restringido en modo invitado"}), 403
        return redirect(url_for("home"))

    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Autenticación requerida"}), 401
    next_url = request.full_path.rstrip("?") if request.path != "/" else "/unidad"
    return redirect(url_for("login_view", next=next_url))


@app.context_processor
def inject_auth_user():
    is_member_logged = bool(session.get("odoo_uid"))
    is_guest = (not is_member_logged) and bool(session.get("is_guest"))
    return {
        "current_user": {
            "uid": session.get("odoo_uid"),
            "name": session.get("odoo_name") or "",
            "login": session.get("odoo_login") or "",
        }
        if is_member_logged
        else None,
        "is_guest": is_guest,
    }


@app.route("/login/guest", methods=["GET", "POST"])
def guest_login():
    if session.get("odoo_uid"):
        return redirect(url_for("home"))
    session.clear()
    session.permanent = True
    session["is_guest"] = True
    return redirect(url_for("home"))


@app.route("/login", methods=["GET", "POST"])
def login_view():
    if session.get("odoo_uid"):
        return redirect(url_for("home"))

    error = ""
    username = ""
    next_url = request.args.get("next") or request.form.get("next") or "/unidad"
    if not next_url.startswith("/") or next_url.startswith("//"):
        next_url = "/unidad"

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        try:
            user_info = authenticate_odoo_user(username, password)
            if user_info:
                session.clear()
                session.permanent = True
                session["odoo_uid"] = user_info["uid"]
                session["odoo_login"] = user_info["login"]
                session["odoo_name"] = user_info["name"]
                return redirect(next_url)
            error = "Credenciales inválidas. Verificá tu usuario/email y contraseña del Panel ArgA."
        except Exception as exc:
            error = "No se pudo conectar con el servidor de autenticación. Intentá nuevamente en unos instantes."

    slides = get_login_backdrop_missions(10)
    return render_template(
        "login.html",
        error=error,
        username=username,
        next_url=next_url,
        slides=slides,
    )


@app.route("/logout")
def logout_view():
    session.clear()
    return redirect(url_for("login_view"))

@app.route("/")
def root():
    return redirect("/unidad")


@app.route("/unidad")
def home():
    spotlight = get_spotlight_activity()
    if session.get("is_guest") and not session.get("odoo_uid"):
        return render_template(
            "home.html",
            active_nav="home",
            spotlight=spotlight,
            guest_only=True,
            metrics=[],
            upcoming=[],
            recent=[],
            trainings=[],
            main_roles=[],
            active_count=0,
            reserve_count=0,
        )
    upcoming = get_upcoming_missions(3)
    recent = get_past_missions(3)
    trainings = get_tuesday_trainings(3)
    roster = get_roster_summary()
    return render_template(
        "home.html",
        active_nav="home",
        spotlight=spotlight,
        guest_only=False,
        metrics=get_metrics(),
        upcoming=upcoming,
        recent=recent,
        trainings=trainings,
        main_roles=roster["main_roles"],
        active_count=roster["active_count"],
        reserve_count=roster["reserve_count"],
    )


@app.route("/unidad/despliegues")
def deployments():
    view = request.args.get("vista", "proximas")
    upcoming = get_upcoming_missions(30)
    past = get_past_missions(30)
    items = past if view == "anteriores" else upcoming
    return render_template(
        "deployments.html",
        active_nav="deployments",
        view=view,
        upcoming=upcoming,
        past=past,
        items=items,
    )


@app.route("/unidad/entrenamientos")
def trainings_view():
    trainings = get_tuesday_trainings(40)
    total_count = len(get_tuesday_trainings())
    return render_template(
        "trainings.html",
        active_nav="trainings",
        trainings=trainings,
        total_count=total_count,
    )


@app.route("/unidad/estructura")
def structure_view():
    structure = get_structure_tree()
    roster = get_roster_summary()
    return render_template(
        "structure.html",
        active_nav="structure",
        structure=structure,
        active_count=roster["active_count"],
        reserve_count=roster["reserve_count"],
    )


@app.route("/unidad/campanas")
def campaigns():
    return render_template(
        "campaigns.html",
        active_nav="campaigns",
        campaigns=get_campaigns(24),
    )


@app.route("/unidad/servidores")
def servers():
    force = request.args.get("refresh") == "1"
    data = get_servers_status(force_refresh=force)
    return render_template(
        "servers.html",
        active_nav="servers",
        servers=data,
    )


@app.route("/unidad/calendario")
def calendar_view():
    today = date.today()
    try:
        year = int(request.args.get("year", today.year))
        month = int(request.args.get("month", today.month))
        if not (1 <= month <= 12):
            month = today.month
        if not (2015 <= year <= 2035):
            year = today.year
    except ValueError:
        year, month = today.year, today.month

    prev_year, prev_month = (year - 1, 12) if month == 1 else (year, month - 1)
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)

    missions = get_calendar_missions(year, month)
    by_day = {}
    for m in missions:
        by_day.setdefault(m["date_raw"], []).append(m)

    cal = pycal.Calendar(firstweekday=0)
    weeks = []
    for week in cal.monthdatescalendar(year, month):
        row = []
        for d in week:
            iso = d.isoformat()
            row.append(
                {
                    "day": d.day,
                    "iso": iso,
                    "in_month": d.month == month,
                    "is_today": d == today,
                    "missions": by_day.get(iso, []),
                }
            )
        weeks.append(row)

    return render_template(
        "calendar.html",
        active_nav="calendar",
        year=year,
        month=month,
        month_name=MONTH_NAMES_ES[month],
        prev_year=prev_year,
        prev_month=prev_month,
        next_year=next_year,
        next_month=next_month,
        weeks=weeks,
        missions=missions,
    )


# ---------------------------------------------------------------------------
# APIs JSON y PUSH
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# RESUMEN IA DE BRIEFING (1 PÁRRAFO)
# ---------------------------------------------------------------------------
def _strip_bbcode_and_html(text):
    if not text:
        return ""
    s = str(text)
    s = re.sub(r"\[/?[a-zA-Z0-9_=*#\"':/.\-]+\]", " ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _fetch_mission_briefing_context(mission_id):
    recs = execute_kw(
        "arga.mission",
        "read",
        [[mission_id]],
        {
            "fields": [
                "name",
                "type_id",
                "campaign_id",
                "world_id",
                "is_reforger",
                "date",
                "weather",
                "location",
                "short_description",
                "storySituation",
                "situation",
                "intelligence",
                "objectives_ids",
                "enemies_ids",
            ]
        },
    )
    if not recs:
        return None
    m = recs[0]

    objectives = []
    if m.get("objectives_ids"):
        try:
            obj_recs = execute_kw(
                "arga.mission.objective",
                "read",
                [m["objectives_ids"]],
                {"fields": ["note", "value"]},
            )
            for o in obj_recs:
                note = _strip_bbcode_and_html(o.get("note"))
                val = _strip_bbcode_and_html(o.get("value"))
                if note and val:
                    objectives.append(f"{note}: {val}")
                elif val or note:
                    objectives.append(val or note)
        except Exception:
            pass

    enemies = []
    if m.get("enemies_ids"):
        try:
            en_recs = execute_kw(
                "arga.mission.enemy",
                "read",
                [m["enemies_ids"]],
                {"fields": ["value"]},
            )
            enemies = [_strip_bbcode_and_html(e.get("value")) for e in en_recs if e.get("value")]
        except Exception:
            pass

    return {
        "id": m["id"],
        "name": m.get("name") or "Misión",
        "type": m["type_id"][1] if m.get("type_id") else "Misión",
        "campaign": m["campaign_id"][1] if m.get("campaign_id") else "",
        "world": m["world_id"][1] if m.get("world_id") else "",
        "game": "Arma Reforger" if m.get("is_reforger") else "Arma 3",
        "weather": _strip_bbcode_and_html(m.get("weather")),
        "location": _strip_bbcode_and_html(m.get("location")),
        "short_description": _strip_bbcode_and_html(m.get("short_description")),
        "story_situation": _strip_bbcode_and_html(m.get("storySituation")),
        "situation": _strip_bbcode_and_html(m.get("situation")),
        "intelligence": _strip_bbcode_and_html(m.get("intelligence")),
        "objectives": objectives,
        "enemies": enemies,
    }


BRIEFING_SUMMARY_RULES = [
    "Resumí el briefing en UN SOLO PÁRRAFO claro, táctico y atrapante en español (máximo 75 palabras).",
    "El tono debe parecer un parte de inteligencia militar profesional de Clan ArgA.",
    "No uses listas, viñetas, títulos, negritas, markdown ni punto y coma (;).",
    "Usá oraciones cortas y directas, con ortografía y puntuación impecables.",
    "Mencioná brevemente el contexto, el objetivo central y la amenaza hostil si figura.",
]


def _call_gemini_summary(briefing_blob):
    if not GEMINI_API_KEY:
        return None
    ia_params = IaParamsDto(
        api_key=GEMINI_API_KEY,
        model=AI_MODEL or "gemini-2.5-flash",
    )
    use_case = IaTextProcessorUseCaseWiring(ia_params=ia_params).get_ia_text_processor_use_case()
    result = use_case.process_text(text=briefing_blob, rules=BRIEFING_SUMMARY_RULES)
    return re.sub(r"\s+", " ", result).strip() if result else None


def _call_openai_summary(prompt_text):
    if not OPENAI_API_KEY:
        return None
    url = "https://api.openai.com/v1/chat/completions"
    body = {
        "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        "messages": [{"role": "user", "content": prompt_text}],
        "temperature": 0.4,
        "max_tokens": 220,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {OPENAI_API_KEY}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    return re.sub(r"\s+", " ", text) if text else None


def _call_ollama_summary(prompt_text):
    if not OLLAMA_BASE_URL:
        return None
    url = f"{OLLAMA_BASE_URL}/api/generate"
    body = {
        "model": os.getenv("OLLAMA_MODEL", AI_MODEL or "llama3"),
        "prompt": prompt_text,
        "stream": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = (data.get("response") or "").strip()
    return re.sub(r"\s+", " ", text) if text else None


def _fallback_briefing_summary(ctx):
    """Genera un resumen coherente de 1 párrafo directamente desde los campos del briefing."""
    chunks = []
    loc = ctx["location"] or ctx["world"]
    intro = f"{ctx['name']} ({ctx['game']})"
    if loc:
        intro += f" se desarrolla en {loc}"
    if ctx["weather"]:
        intro += f" con clima {ctx['weather'].lower()}"
    chunks.append(intro + ".")

    core = ctx["situation"] or ctx["story_situation"] or ctx["short_description"]
    if core:
        sentences = re.split(r"(?<=[.!?])\s+", core)
        picked = " ".join(sentences[:2]).strip()
        chunks.append(_clean_brief(picked, 240))

    if ctx["objectives"]:
        objs = "; ".join(ctx["objectives"][:2])
        chunks.append(f"Objetivo principal: {_clean_brief(objs, 140)}.")
    elif ctx["intelligence"]:
        chunks.append(f"Inteligencia: {_clean_brief(ctx['intelligence'], 140)}")

    if ctx["enemies"]:
        chunks.append(f"Fuerzas hostiles estimadas: {_clean_brief(', '.join(ctx['enemies'][:2]), 90)}.")

    return re.sub(r"\s+", " ", " ".join(chunks)).strip()


def get_mission_ai_summary(mission_id):
    def _fetch():
        ctx = _fetch_mission_briefing_context(mission_id)
        if not ctx:
            return {"ok": False, "error": "Misión no encontrada."}

        briefing_blob = (
            f"Título: {ctx['name']}\n"
            f"Tipo: {ctx['type']} | Juego: {ctx['game']} | Mapa: {ctx['world']}\n"
            f"Campaña: {ctx['campaign'] or 'N/A'} | Ubicación: {ctx['location'] or 'N/A'} | Clima: {ctx['weather'] or 'N/A'}\n"
            f"Descripción corta: {ctx['short_description'] or 'N/A'}\n"
            f"Situación histórica: {ctx['story_situation'] or 'N/A'}\n"
            f"Situación: {ctx['situation'] or 'N/A'}\n"
            f"Inteligencia: {ctx['intelligence'] or 'N/A'}\n"
            f"Objetivos: {'; '.join(ctx['objectives']) if ctx['objectives'] else 'N/A'}\n"
            f"Enemigos: {'; '.join(ctx['enemies']) if ctx['enemies'] else 'N/A'}\n"
        )
        prompt = (
            "Sos el oficial de inteligencia de Clan ArgA (comunidad argentina de simulación militar). "
            "Resumí el siguiente briefing de misión en UN SOLO PÁRRAFO claro, táctico y atrapante en español rioplatense/neutro "
            "(máximo 75 palabras, sin listas, sin viñetas, sin títulos ni markdown). "
            "Mencioná brevemente el contexto, el objetivo central y la amenaza si figura.\n\n"
            + briefing_blob
        )

        summary = None
        provider = "briefing"
        for name, caller, arg in (
            ("Inteligencia IA", _call_gemini_summary, briefing_blob),
            ("Inteligencia IA", _call_openai_summary, prompt),
            ("Inteligencia IA", _call_ollama_summary, prompt),
        ):
            try:
                res = caller(arg)
                if res:
                    summary = res
                    provider = name
                    break
            except Exception:
                continue

        if not summary:
            summary = _fallback_briefing_summary(ctx)
            provider = "Resumen táctico"

        return {
            "ok": True,
            "mission_id": mission_id,
            "title": ctx["name"],
            "summary": summary,
            "provider": provider,
        }

    return cached(f"ai_summary_{mission_id}", _fetch, ttl=3600)


@app.route("/api/briefing-summary/<int:mission_id>")
def api_briefing_summary(mission_id):
    return jsonify(get_mission_ai_summary(mission_id))

@app.route("/api/destacada")
def api_spotlight():
    return jsonify(get_spotlight_activity())


@app.route("/api/estructura")
def api_structure():
    return jsonify(get_structure_tree())


@app.route("/api/despliegues")
def api_deployments():
    return jsonify({"proximas": get_upcoming_missions(30), "anteriores": get_past_missions(20)})


@app.route("/api/entrenamientos")
def api_trainings():
    return jsonify({"entrenamientos_martes": get_tuesday_trainings(50)})


@app.route("/api/calendario")
def api_calendar():
    today = date.today()
    year = int(request.args.get("year", today.year))
    month = int(request.args.get("month", today.month))
    return jsonify({"year": year, "month": month, "missions": get_calendar_missions(year, month)})


@app.route("/api/servidores")
def api_servers():
    force = request.args.get("refresh") == "1"
    return jsonify(get_servers_status(force_refresh=force))


@app.route("/api/personal")
def api_roster():
    return jsonify(get_roster_summary())


@app.route("/api/push/public-key")
def api_push_key():
    vapid = _get_or_create_vapid()
    return jsonify(
        {
            "enabled": bool(vapid),
            "publicKey": vapid["public_key"] if vapid else "",
        }
    )


@app.route("/api/push/subscribe", methods=["POST"])
def api_push_subscribe():
    sub = request.get_json(silent=True)
    if not sub or not sub.get("endpoint"):
        return jsonify({"ok": False, "error": "Suscripción inválida"}), 400
    with _PUSH_LOCK:
        subs = VAULT.load_json("subscriptions.enc", [], legacy_plain_name="subscriptions.json")
        if not any(s.get("endpoint") == sub["endpoint"] for s in subs):
            subs.append(sub)
            VAULT.save_json("subscriptions.enc", subs, legacy_plain_name="subscriptions.json")
    return jsonify({"ok": True, "total": len(subs)})


@app.route("/api/push/unsubscribe", methods=["POST"])
def api_push_unsubscribe():
    data = request.get_json(silent=True) or {}
    endpoint = data.get("endpoint")
    with _PUSH_LOCK:
        subs = VAULT.load_json("subscriptions.enc", [], legacy_plain_name="subscriptions.json")
        subs = [s for s in subs if s.get("endpoint") != endpoint]
        VAULT.save_json("subscriptions.enc", subs, legacy_plain_name="subscriptions.json")
    return jsonify({"ok": True})


@app.route("/api/push/test", methods=["POST"])
def api_push_test():
    imminent = get_imminent_missions()
    if imminent:
        first = imminent[0]
        m = first["mission"]
        prefix = "¡Misión HOY!" if first["when"] == "hoy" else "Misión confirmada MAÑANA"
        payload = {
            "title": f"{prefix}: {m['title']}",
            "body": f"{m['date']} · Mapa: {m['world']} ({m['game']})",
            "url": m["url"] or "/unidad",
            "tag": "arga-test",
        }
    else:
        payload = {
            "title": "Clan ArgA · Alertas activadas",
            "body": "Te avisaremos automáticamente cuando haya una misión confirmada para hoy o mañana.",
            "url": "/unidad/calendario",
            "tag": "arga-test",
        }
    sent = _send_push_to_all(payload)
    return jsonify({"ok": True, "sent": sent, "payload": payload})


@app.route("/api/push/alerts")
def api_push_alerts():
    return jsonify({"alerts": get_imminent_missions()})


@app.errorhandler(Exception)
def handle_error(err):
    app.logger.exception("Error interno no controlado")
    return (
        render_template(
            "error.html",
            active_nav="",
            error_message="No se pudo completar la solicitud en este momento.",
        ),
        500,
    )


def _start_background_warmup():
    """Pre-calienta el caché en segundo plano al arrancar para que las primeras vistas carguen al instante."""

    def _warm():
        time.sleep(1)
        for fn in (
            lambda: get_login_backdrop_missions(10),
            get_roster_summary,
            get_spotlight_activity,
            get_metrics,
            lambda: get_upcoming_missions(30),
            lambda: get_past_missions(24),
            lambda: get_tuesday_trainings(40),
            lambda: get_campaigns(24),
        ):
            try:
                fn()
            except Exception:
                pass

    threading.Thread(target=_warm, daemon=True).start()


if __name__ == "__main__":
    _start_push_scheduler()
    _start_background_warmup()
    app.run(debug=False, host="0.0.0.0", port=5000, threaded=True)
