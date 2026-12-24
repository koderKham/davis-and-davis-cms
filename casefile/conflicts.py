"""Name matching for conflict checks. Tuned to over-report: a person makes the decision."""
import json
import re
import unicodedata
from difflib import SequenceMatcher

from .db import one, rows

ORG_WORDS = {"inc", "incorporated", "llc", "llp", "lp", "pllc", "pc", "pa", "ltd", "limited", "corp", "corporation",
             "co", "company", "plc", "gmbh"}
NOISE = ORG_WORDS | {"the", "and", "of", "mr", "mrs", "ms", "dr", "jr", "sr", "ii", "iii", "iv", "esq", "hon"}
NICKNAMES = [
    {"robert", "bob", "rob", "bobby", "robbie"}, {"william", "bill", "will", "billy", "liam"},
    {"richard", "rick", "dick", "rich", "ricky"}, {"james", "jim", "jimmy", "jamie"}, {"john", "jack", "johnny", "jon"},
    {"michael", "mike", "mick"}, {"elizabeth", "liz", "beth", "betty", "eliza", "lisa", "libby"},
    {"margaret", "peggy", "maggie", "meg", "marge"}, {"katherine", "catherine", "kathryn", "kate", "katie", "kathy", "cathy"},
    {"thomas", "tom", "tommy"}, {"joseph", "joe", "joey"}, {"charles", "charlie", "chuck"},
    {"edward", "ed", "eddie", "ted", "ned"}, {"theodore", "ted", "theo"}, {"anthony", "tony"}, {"daniel", "dan", "danny"},
    {"david", "dave"}, {"steven", "stephen", "steve"}, {"christopher", "chris"}, {"christina", "christine", "chris", "tina"},
    {"patricia", "pat", "patty", "trish"}, {"patrick", "pat"}, {"susan", "sue", "susie"}, {"jennifer", "jen", "jenny"},
    {"rebecca", "becky", "becca"}, {"matthew", "matt"}, {"andrew", "andy", "drew"}, {"samuel", "sam"}, {"samantha", "sam"},
    {"benjamin", "ben"}, {"alexander", "alex"}, {"alexandra", "alex", "sandra"}, {"nicholas", "nick"}, {"gregory", "greg"},
    {"timothy", "tim"}, {"lawrence", "larry"}, {"kenneth", "ken"}, {"ronald", "ron"}, {"donald", "don"}, {"deborah", "debra", "deb", "debbie"},
    {"jose", "pepe"}, {"francisco", "paco", "pancho"}, {"francis", "frank"}, {"barbara", "barb"}, {"victoria", "vicky", "tori"},
]
RANK = {"strong": 0, "likely": 1, "possible": 2}


def tokens(name):
    text = unicodedata.normalize("NFKD", name.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    words = re.sub(r"[^\w\s]", "", re.sub(r"[-/,&]", " ", text)).split()
    return [w for w in words if w not in NOISE] or words


def _token_score(a, b):
    if a == b:
        return 1.0
    if any(a in group and b in group for group in NICKNAMES):
        return 0.97
    if (len(a) == 1 or len(b) == 1) and a[0] == b[0]:
        return 0.8
    if min(len(a), len(b)) < 4:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    return ratio if ratio >= 0.8 else 0.0


def looks_like_org(name):
    return bool(set(re.sub(r"[^\w\s]", "", name.casefold()).split()) & ORG_WORDS)


def compare(name, other):
    """Return 'strong', 'likely', 'possible' or None."""
    a, b = tokens(name), tokens(other)
    if not a or not b:
        return None
    if sorted(a) == sorted(b) or "".join(a) == "".join(b):
        return "strong"
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    left, scores = list(long), []
    for tok in short:
        best = max(left, key=lambda t: _token_score(tok, t))
        scores.append(_token_score(tok, best))
        left.remove(best)
    if min(scores) > 0:
        if len(short) == 1 and len(long) > 1:
            return "possible"
        mean = sum(scores) / len(scores)
        return "strong" if mean >= 0.95 else "likely" if mean >= 0.84 else "possible"
    if SequenceMatcher(None, "".join(a), "".join(b)).ratio() >= 0.88:
        return "likely"
    if not looks_like_org(name) and not looks_like_org(other) and a[-1] == b[-1] and len(a) <= 4 and len(b) <= 4:
        return "possible"  # same last name: may be a relative
    return None


def aliases(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def matter_terms(matter):
    """Every name that a conflict check on this matter has to cover."""
    client = one("SELECT * FROM clients WHERE id = ?", matter["client_id"])
    names = [client["name"], *aliases(client["aliases"])]
    names += [p["name"] for p in rows("SELECT name FROM parties WHERE matter_id = ? ORDER BY id", matter["id"])]
    return list(dict.fromkeys(names))


def search(names, matter=None):
    """Search all clients and parties, open and closed. Restricted matters are reported without detail.

    With a matter, its own parties are skipped, and its client record is skipped
    only for the client's own names, so an adverse party who IS the client still shows.
    """
    from .security import visible

    own = set()
    if matter:
        client = one("SELECT * FROM clients WHERE id = ?", matter["client_id"])
        own = {client["name"], *aliases(client["aliases"])}
    records = []
    for c in rows("SELECT * FROM clients"):
        for alias in [c["name"], *aliases(c["aliases"])]:
            records.append({"name": alias, "role": "Client", "client_id": c["id"], "source": c["name"]})
    for p in rows(f"""SELECT p.name, p.role, m.id, m.number, m.title, m.status, m.restricted, u.name lawyer, {visible()} ok
                      FROM parties p JOIN matters m ON m.id = p.matter_id JOIN users u ON u.id = m.responsible_id"""):
        if matter and p["id"] == matter["id"]:
            continue
        label = f"{p['number']} {p['title']} ({p['status'].replace('_', ' ')})" if p["ok"] else \
            f"Restricted matter: ask {p['lawyer']}"
        records.append({"name": p["name"], "role": p["role"], "matter_id": p["id"] if p["ok"] else None, "source": label})
    hits = []
    for name in names:
        for r in records:
            if matter and name in own and r.get("client_id") == matter["client_id"]:
                continue
            strength = compare(name, r["name"])
            if strength:
                hits.append({"term": name, "strength": strength, **r})
    hits.sort(key=lambda h: (RANK[h["strength"]], h["term"], h["name"]))
    return hits


def state(matter):
    """Latest check on a matter, and which of its current names that check did not cover."""
    check = one("""SELECT cc.*, u.name runner, d.name decider FROM conflict_checks cc JOIN users u ON u.id = cc.run_by
                   LEFT JOIN users d ON d.id = cc.decided_by WHERE matter_id = ? ORDER BY cc.id DESC LIMIT 1""", matter["id"])
    needed = matter_terms(matter)
    missing = [n for n in needed if not check or n not in json.loads(check["terms"])]
    cleared = bool(check and check["decision"] in ("clear", "waived") and not missing)
    return {"check": check, "missing": missing, "cleared": cleared}
