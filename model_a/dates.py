"""Resolve relative dates in code (never left to the model): today, tomorrow, this/next <weekday>, this weekend."""

from datetime import datetime, timedelta

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def fmt(d):
    return f"{DAYS[d.weekday()]} {d.strftime('%b')} {d.day} ({d.strftime('%Y-%m-%d')})"


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]


def mentioned_dates(text: str, today: datetime):
    """Dates a request refers to, resolved in code: today / tomorrow / (this|next) <weekday> / <month> <day>.
    A bare weekday means the coming one (today counts if it is that weekday)."""
    import re
    t = today.date() if isinstance(today, datetime) else today
    s, out = text.lower(), []
    if re.search(r"\btoday\b|\btonight\b", s):
        out.append(t)
    if re.search(r"\btomorrow\b", s):
        out.append(t + timedelta(days=1))
    for m in re.finditer(r"\b(next\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", s):
        ahead = (DAYS.index(m.group(2).capitalize()) - t.weekday()) % 7
        out.append(t + timedelta(days=ahead + (7 if m.group(1) else 0)))
    for m in re.finditer(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b", s):
        mon = [x[:3] for x in MONTHS].index(m.group(1)) + 1
        try:
            out.append(t.replace(month=mon, day=int(m.group(2))))
        except ValueError:
            pass
    return list(dict.fromkeys(out))


def period(text: str, today: datetime):
    """Date range named in a request, resolved in code: this/next/last week, this month, today, tomorrow,
    yesterday, weekend, or the dates mentioned. Returns (from, to) as YYYY-MM-DD, or None."""
    import re
    t = today.date() if isinstance(today, datetime) else today
    s = text.lower()
    mon = t - timedelta(days=t.weekday())
    first = t.replace(day=1)
    nxt = first.replace(month=first.month % 12 + 1, year=first.year + (first.month == 12))
    if re.search(r"\bnext week\b", s):
        a = mon + timedelta(days=7); return a.isoformat(), (a + timedelta(days=6)).isoformat()
    if re.search(r"\blast week\b", s):
        a = mon - timedelta(days=7); return a.isoformat(), (a + timedelta(days=6)).isoformat()
    if re.search(r"\bthis week\b|\bthe week\b", s):
        return mon.isoformat(), (mon + timedelta(days=6)).isoformat()
    if re.search(r"\b(this|the) weekend\b", s):
        sat = t + timedelta(days=(5 - t.weekday()) % 7); return sat.isoformat(), (sat + timedelta(days=1)).isoformat()
    if re.search(r"\bthis month\b|\bso far\b|\bin november\b|\bthe month\b", s):
        return first.isoformat(), (nxt - timedelta(days=1)).isoformat()
    days = mentioned_dates(text, today)
    if re.search(r"\byesterday\b", s):
        days.append(t - timedelta(days=1))
    if days:
        return min(days).isoformat(), max(days).isoformat()
    return None


def date_table(today: datetime) -> str:
    """A small lookup table the planner uses instead of doing date arithmetic itself."""
    t = today.date() if isinstance(today, datetime) else today
    rows = [f"today = {fmt(t)}", f"tomorrow = {fmt(t + timedelta(days=1))}",
            f"yesterday = {fmt(t - timedelta(days=1))}"]
    for i, name in enumerate(DAYS):
        ahead = (i - t.weekday()) % 7
        this = t + timedelta(days=ahead)
        rows.append(f"this {name} = {fmt(this)}" + ("  (= today)" if ahead == 0 else ""))
        rows.append(f"next {name} = {fmt(this + timedelta(days=7))}")
    rows.append("in N days: " + "; ".join(f"in {n} days = {fmt(t + timedelta(days=n))}" for n in range(2, 8)))
    sat = t + timedelta(days=(5 - t.weekday()) % 7)
    rows.append(f"this weekend = {fmt(sat)} and {fmt(sat + timedelta(days=1))}")
    mon = t - timedelta(days=t.weekday())
    rows.append(f"this week = {fmt(mon)} to {fmt(mon + timedelta(days=6))}")
    first = t.replace(day=1)
    nxt = (first.replace(year=first.year + 1, month=1) if first.month == 12 else first.replace(month=first.month + 1))
    last = nxt - timedelta(days=1)
    rows.append(f"this month = {first:%B %Y} ({last.day} days); today is day {t.day}; "
                f"days left after today = {(last - t).days} ({fmt(t + timedelta(days=1))} to {fmt(last)})")
    days = [first + timedelta(days=i) for i in range(last.day)]
    rows.append("month calendar: " + ", ".join(f"{DAYS[d.weekday()][:3]} {d.day}" for d in days))
    return "\n".join(rows)
