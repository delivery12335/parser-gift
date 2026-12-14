"""Price leaders and collection counters from bounded, price-sorted observations."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime

from .domain import difference, fmt
from .limits import DISCOUNT, STARS_TARGET, accepts
from .providers import N

TITLES = {
    "DEAL": "⚡ Низкая цена",
    "CHEAPEST": "🏷 Самый дешёвый",
    "PRICE_DROP": "📉 Снижение цены",
    "UPGRADE": "🆙 Новые апгрейды",
}


async def archive_stale(db, ts):
    """Keep older discoveries searchable without draining a backlog of stale prices."""
    await db.do(
        """UPDATE notifications SET status='history'
        WHERE nid IN (SELECT n.nid FROM notifications n JOIN events e USING(eid)
          JOIN user_settings u USING(uid)
          WHERE n.status='pending' AND n.priority=0 AND n.attempts=0 AND u.digest=0 AND u.quiet IS NULL
          AND n.due < ? AND e.kind IN ('CHEAPEST','PRICE_DROP'))""",
        ts - 30,
    )


def leaders(offers, last):
    """A tie is a minimum but never a discount. Prefer the existing leader on ties."""
    result = {}
    for currency, prices in offers.items():
        if not prices:
            continue
        prior = last.get(currency, {}).get("gid")
        ranked = sorted(prices.items(), key=lambda pair: (pair[1], pair[0] != prior, pair[0]))
        gid, price = ranked[0]
        ref = ranked[1][1] if len(ranked) > 1 else None
        result[currency] = {"gid": gid, "price": price, "ref": ref}
    return result


def discounted(leader):
    ref = leader.get("ref")
    return bool(ref and 0 < leader["price"] * 100 <= ref * (100 - DISCOUNT))


@dataclass(frozen=True)
class Alert:
    eid: int
    currency: str | None
    price: int | None
    body: str
    fixed: bool = False
    discount: bool = False
    special_only: bool = False
    new_price: bool = False

    def notification(self, pref, due):
        if not accepts(pref, self.currency, self.price):
            return None
        mode = pref.price_mode
        if self.special_only and mode == "all":
            return None
        reasons = []
        using_fixed = self.fixed and mode in ("fixed", "both")
        if using_fixed and self.new_price:
            reasons.append(f"до {STARS_TARGET} ⭐")
        if self.discount and mode in ("discount", "both") and (not using_fixed or self.new_price):
            reasons.append(f"ниже Floor на {DISCOUNT}% или больше")
        body = self.body
        status = "pending"
        if reasons:
            heading = "⚡ " + (
                "Снижение цены" if body.startswith(TITLES["PRICE_DROP"]) else "Низкая цена"
            )
            parts = body.splitlines()
            parts[0] = heading + " · " + parts[0].partition(" · ")[2]
            parts.insert(3, "⚡ " + " · ".join(reasons))
            body = "\n".join(parts)
        elif self.currency and mode != "all":
            if self.special_only:
                return None
            status = "history"
        return pref.uid, self.eid, body, due, self.price, int(bool(reasons)), status


async def observe(
    db, state, source, ts, gifts, offers, subscribers, queue_limit, drops, recent_rank, arrivals
):
    """Write only the three feed categories in the same transaction as the scan."""
    key = f"market:{state.cid}"
    last = json.loads(await db.get(key, "{}"))
    previous = last.get("issued", 0)
    issued = max([previous] + [g.issued for g in gifts.values() if g.issued])
    current = leaders(offers, last)
    await db.put(key, json.dumps({**current, "issued": issued, "at": ts}))
    if not state.baseline or not subscribers:
        return
    timestamp = datetime.fromtimestamp(ts, UTC).astimezone().strftime("%d.%m.%Y %H:%M:%S")
    title = state.title or str(state.cid)
    alerts = []
    if previous and issued > previous:
        eid = (
            await db.do(
                """INSERT INTO events(source,kind,version,at,collection_id)
            VALUES(?,'UPGRADE',?,?,?)""",
                source,
                issued,
                ts,
                state.cid,
            )
        ).lastrowid
        alerts.append(
            Alert(
                eid,
                None,
                None,
                (
                    f"🆙 Новые апгрейды · {title}\nУлучшено ещё {issued - previous} · всего {issued}\n"
                    f"Счётчик коллекции {previous} → {issued}\nОбнаружено {timestamp}"
                ),
            )
        )

    def price_alert(eid, gid, c, prior=None, special_only=False):
        leader = current[c]
        price = offers[c][gid]
        fixed = c == "Stars" and 0 < price <= STARS_TARGET * N
        discount = gid == leader["gid"] and discounted(leader)
        body = price_body(title, source, gifts[gid], c, price, leader, prior, timestamp)
        new_price = prior is not None or (gid, c) in arrivals
        alerts.append(Alert(eid, c, price, body, fixed, discount, special_only, new_price))

    # A drop owns its event even if it also sets the minimum or hits both targets.
    candidates = {}
    watch_discount = any(pref.price_mode in ("both", "discount") for pref in subscribers)
    watch_fixed = any(pref.price_mode in ("both", "fixed") for pref in subscribers)
    for c, leader in current.items():
        gid, p = leader["gid"], leader["price"]
        old = last.get(c)
        if (gid, c) in drops:
            continue
        if not old or old["gid"] != gid or p < old["price"]:
            candidates[gid, c] = "CHEAPEST"
        elif (
            watch_discount
            and discounted(leader)
            and (not discounted(old) or (gid, c) in arrivals)
            and p == old["price"]
        ):
            # The next cheapest offer moved away from an unchanged leader.
            candidates[gid, c] = "DEAL"
    if watch_fixed:
        for gid, price in offers.get("Stars", {}).items():
            if (gid, "Stars") in arrivals and 0 < price <= STARS_TARGET * N:
                candidates.setdefault((gid, "Stars"), "DEAL")
    for (gid, c), kind in candidates.items():
        eid = (
            await db.do(
                """INSERT INTO events(source,gid,currency,kind,version,at,collection_id)
                VALUES(?,?,?,?,?,?,?)""",
                source,
                gid,
                c,
                kind,
                state.step + 1,
                ts,
                state.cid,
            )
        ).lastrowid
        price_alert(eid, gid, c, special_only=kind == "DEAL")

    def recency(pair):
        gid, c = pair
        return recent_rank.get(gid, len(recent_rank)), -difference(drops[pair][1], offers[c][gid])

    for gid, c in sorted(drops, key=recency):
        eid, prior = drops[gid, c]
        price_alert(eid, gid, c, prior)
    if not alerts:
        return
    await archive_stale(db, ts)
    for pref in subscribers:
        due = (ts // pref.digest + 1) * pref.digest if pref.digest else ts
        await db.batch(
            """INSERT INTO notifications(uid,eid,body,due,observed_price,priority,status)
            VALUES(?,?,?,?,?,?,?)""",
            [row for alert in alerts if (row := alert.notification(pref, due))],
        )
    # Never roll back a whole scan when Telegram is slower than the marketplace.
    await db.do(
        """UPDATE notifications SET status='history' WHERE nid IN (
        SELECT n.nid FROM notifications n JOIN events e USING(eid) WHERE n.status='pending'
        ORDER BY n.priority DESC, CASE e.kind WHEN 'UPGRADE' THEN 0 WHEN 'CHEAPEST' THEN 1 ELSE 2 END,
                 e.at DESC,n.nid LIMIT -1 OFFSET ?)""",
        queue_limit,
    )


def price_body(title, source, g, c, price, leader, prior, timestamp):
    heading = TITLES["PRICE_DROP" if prior else "CHEAPEST"]
    amount = f"{fmt(price)} {c}"
    if prior:
        amount = f"{fmt(prior)} {c} → {amount}"
    lines = [f"{heading} · {source}", f"{title} #{g.num or '—'}", f"Цена {amount}"]
    if prior and price == leader["price"]:
        lines.append("🏷 Минимум коллекции")
    ref = leader["ref"] if g.gid == leader["gid"] else leader["price"]
    if ref:
        gap = difference(ref, price)
        detail = f"Floor без подарка {fmt(ref)} {c}"
        if gap > 0:
            detail += f" · ниже на {gap:.2f}%"
        lines.append(detail)
    lines.append(f"Обнаружено {timestamp}")
    return "\n".join(lines)
