"""계정 설정 JSON 안의 이름별 검색조건. 시세·인증 정보는 저장하지 않음."""
import copy
import uuid

KEY = "condition_presets"
LIMIT = 10


def library(document):
    raw = document.get(KEY, {}) if isinstance(document, dict) else {}
    if not isinstance(raw, dict) or raw.get("version") != 1:
        return {"version": 1, "items": [], "default_id": None}
    items, ids, names = [], set(), set()
    candidates = raw.get("items", [])
    for item in candidates[:LIMIT] if isinstance(candidates, list) else []:
        if not isinstance(item, dict):
            continue
        ident, name, settings = item.get("id"), item.get("name"), item.get("settings")
        if (not isinstance(ident, str) or not ident or len(ident) > 80
                or not isinstance(name, str) or not name.strip() or len(name) > 40
                or not isinstance(settings, dict) or ident in ids or name.strip() in names):
            continue
        items.append({"id": ident, "name": name.strip(), "settings": copy.deepcopy(settings)})
        ids.add(ident)
        names.add(name.strip())
    default = raw.get("default_id")
    return {"version": 1, "items": items, "default_id": default if isinstance(default, str) and default in ids else None}


def initial_settings(document):
    book = library(document)
    for item in book["items"]:
        if item["id"] == book["default_id"]:
            return copy.deepcopy(item["settings"])
    return copy.deepcopy(document) if isinstance(document, dict) else {}


def save_named(document, name, settings, *, overwrite=False, make_default=False):
    name = name.strip()
    if not name or len(name) > 40:
        raise ValueError("조건 이름은 공백을 제외한 1~40자로 입력하세요.")
    book = library(document)
    item = next((x for x in book["items"] if x["name"] == name), None)
    if item and not overwrite:
        raise ValueError("같은 이름이 있습니다. 덮어쓰기를 선택하거나 다른 이름을 입력하세요.")
    if item is None:
        if len(book["items"]) >= LIMIT:
            raise ValueError("조건은 최대 10개입니다. 기존 이름을 선택해 덮어쓰세요.")
        item = {"id": str(uuid.uuid4()), "name": name}
        book["items"].append(item)
    item["settings"] = copy.deepcopy(settings)
    if make_default:
        book["default_id"] = item["id"]
    result = copy.deepcopy(document) if isinstance(document, dict) else {}
    result.update(copy.deepcopy(settings))  # Keep legacy single-setting clients compatible.
    result[KEY] = book
    return result


def set_default(document, ident):
    book = library(document)
    if ident is not None and ident not in {x["id"] for x in book["items"]}:
        raise ValueError("저장한 조건을 다시 선택하세요.")
    result = copy.deepcopy(document)
    book["default_id"] = ident
    result[KEY] = book
    return result


def merge_current(document, settings):
    result = copy.deepcopy(document) if isinstance(document, dict) else {}
    result.update(copy.deepcopy(settings))
    return result
