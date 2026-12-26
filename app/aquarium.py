"""Decorating projects. The first is an aquarium; finished projects can be archived to a
gallery and a new one started (other project types can reuse this shape later)."""
import random
import tomllib
import uuid

from . import economy
from .config import ROOT
from .scheduler import today, utcnow

PROJECTS = "projects"
SEEN = "seen"          # which shop items were there when she last looked
INVENTORY = "inventory"  # fish and decorations taken out of the tank; shared by all her tanks
SHOP = ROOT / "shop.toml"


def shop() -> dict:
    with open(SHOP, "rb") as f:
        return tomllib.load(f)


def catalog() -> dict[str, dict]:
    return {i["id"]: i for i in shop()["item"]}


def on_sale(item: dict) -> bool:
    return "until" not in item or today() <= item["until"]


def _for_sale() -> set[str]:
    return {i for i, it in catalog().items() if on_sale(it)}


def _new_project(n: int) -> dict:
    return {"id": uuid.uuid4().hex[:10], "type": "aquarium", "name": f"Aquarium {n}", "status": "active",
            "created": utcnow().isoformat(), "archived_at": None, "items": [], "upgrades": [],
            "tank": {"background": None, "sand": None}}


def active(store) -> dict:
    projects = store.docs(PROJECTS)
    a = next((p for p in projects.values() if p["status"] == "active"), None)
    if not a:
        a = _new_project(len(projects) + 1)
        store.put_docs(PROJECTS, [a])
    return a


def owned_upgrades(store) -> set[str]:
    """Tank upgrades she has bought for any tank: they stay hers when she starts a new one."""
    return {u for p in store.docs(PROJECTS).values() for u in p.get("upgrades", [])}


def capacity(store) -> int:
    t = shop()["tank"]
    return t["big_capacity"] if "big-tank" in owned_upgrades(store) else t["capacity"]


def inventory(store) -> list[dict]:
    doc = store.get_doc(INVENTORY, "items")
    return doc["items"] if doc else []


def _save_inventory(store, items: list[dict]) -> None:
    store.put_docs(INVENTORY, [{"id": "items", "items": items}])


def view(store) -> dict:
    p = active(store)
    items = catalog()
    upgrades = owned_upgrades(store)
    stored = inventory(store)
    for it in items.values():
        it["limited"] = "until" in it and on_sale(it)
        it["owned"] = it["id"] in upgrades if it["category"] == "tank" else \
            sum(1 for x in p["items"] + stored if x["item"] == it["id"])
    archived = sorted((x for x in store.docs(PROJECTS).values() if x["status"] == "archived"),
                      key=lambda x: x["archived_at"])
    return {"project": p, "capacity": capacity(store), "balance": economy.balance(store),
            "gallery": archived, "inventory": stored,
            "names": {i: it["name"] for i, it in items.items()},   # incl. items no longer for sale
            # An upgrade she owns stays listed after its sale ends, so she can still switch to it.
            "shop": [it for it in items.values() if on_sale(it) or (it["category"] == "tank" and it["owned"])]}


def has_new_items(store) -> bool:
    """Has anything been added to the shop since she last opened the aquarium?"""
    seen = store.get_doc(SEEN, "shop") or {"items": []}
    return not _for_sale() <= set(seen["items"])


def mark_seen(store) -> None:
    if has_new_items(store):
        store.put_docs(SEEN, [{"id": "shop", "items": sorted(_for_sale())}])


def buy(store, item_id: str, rng=random) -> dict:
    item = catalog().get(item_id)
    if not item:
        raise ValueError("unknown item")
    if not on_sale(item):
        raise ValueError("no longer for sale")
    p = active(store)
    if item["category"] == "tank":
        if item_id in owned_upgrades(store):
            raise ValueError("already owned")
    elif len(p["items"]) >= capacity(store):
        raise ValueError("the tank is full")
    if economy.balance(store) < item["price"]:
        raise ValueError("not enough credits")
    economy.award(store, "purchase", -item["price"], item_id)
    if item["category"] == "tank":
        p["upgrades"].append(item_id)
        _apply(p, item_id)
    else:
        p["items"].append({"uid": uuid.uuid4().hex[:8], "item": item_id, **_drop_spot(item_id, rng)})
    store.put_docs(PROJECTS, [p])
    return p


def _drop_spot(item_id: str, rng=random) -> dict:
    swims = catalog().get(item_id, {}).get("category") == "fish"
    return {"x": round(rng.uniform(10, 85), 1), "y": round(rng.uniform(15, 60), 1) if swims else 0}


def stash(store, uid: str) -> dict:
    """Take a fish or decoration out of the tank and keep it in the inventory."""
    p = active(store)
    it = next((x for x in p["items"] if x["uid"] == uid), None)
    if not it:
        raise ValueError("that isn't in the tank")
    p["items"].remove(it)
    store.put_docs(PROJECTS, [p])
    _save_inventory(store, inventory(store) + [{"uid": it["uid"], "item": it["item"], "from": p["id"]}])
    return p


def place(store, uid: str, rng=random) -> dict:
    """Put something from the inventory back into the tank. `swapped`: it came out of a different tank."""
    stored = inventory(store)
    it = next((x for x in stored if x["uid"] == uid), None)
    if not it:
        raise ValueError("that isn't in your inventory")
    p = active(store)
    if len(p["items"]) >= capacity(store):
        raise ValueError("the tank is full")
    p["items"].append({"uid": it["uid"], "item": it["item"], **_drop_spot(it["item"], rng)})
    store.put_docs(PROJECTS, [p])
    _save_inventory(store, [x for x in stored if x["uid"] != uid])
    return {"project": p, "swapped": bool(it.get("from")) and it["from"] != p["id"]}


def _apply(p: dict, item_id: str) -> None:
    slot = "background" if item_id.startswith("bg-") else "sand" if item_id.startswith("sand-") else None
    if slot:
        p.setdefault("tank", {})[slot] = item_id


def use_upgrade(store, item_id: str | None, slot: str) -> dict:
    """Switch between owned backgrounds/sands (None = the default look)."""
    p = active(store)
    if item_id and item_id not in owned_upgrades(store):
        raise ValueError("not owned")
    p.setdefault("tank", {})[slot] = item_id
    store.put_docs(PROJECTS, [p])
    return p


def save_layout(store, positions: dict[str, dict]) -> bool:
    """positions: uid -> {x, y} (percent of tank). Returns True if anything moved."""
    p = active(store)
    moved = False
    for it in p["items"]:
        new = positions.get(it["uid"])
        if new:
            x, y = max(0, min(100, float(new["x"]))), max(0, min(100, float(new.get("y", it["y"]))))
            moved |= (x, y) != (it["x"], it["y"])
            it["x"], it["y"] = round(x, 1), round(y, 1)
    store.put_docs(PROJECTS, [p])
    return moved


def archive(store, name: str | None) -> dict:
    p = active(store)
    if not p["items"]:
        raise ValueError("add something to the tank before archiving it")
    p["status"], p["archived_at"] = "archived", utcnow().isoformat()
    if name:
        p["name"] = name.strip()[:40]
    store.put_docs(PROJECTS, [p])
    return active(store)


def stats(store) -> dict:
    p = active(store)
    items = catalog()
    corals = {i for i, it in items.items() if it["category"] == "coral"}
    fish = {i for i, it in items.items() if it["category"] == "fish"}
    owned = {x["item"] for x in p["items"] + inventory(store)}   # "own one of every coral"
    bought = {r["detail"] for r in store.records(economy.LEDGER) if r["source"] == "purchase"}
    return {
        "fish_owned": sum(1 for x in p["items"] if items.get(x["item"], {}).get("category") == "fish"),
        "corals_complete": int(corals <= owned),
        "whale_shark": int("whale-shark" in bought),
        # every fish she has bought: in this tank, her inventory or an older tank in the gallery
        "fish_collected": sum(1 for r in store.records(economy.LEDGER)
                              if r["source"] == "purchase" and r["detail"] in fish),
        "projects_archived": sum(1 for x in store.docs(PROJECTS).values() if x["status"] == "archived"),
    }
