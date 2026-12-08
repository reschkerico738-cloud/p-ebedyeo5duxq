#!/usr/bin/env python3
import json, subprocess, sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HOST = "vplan.bbs-landstuhl.de"
IP = "85.214.147.77"
URL = f"http://{HOST}/daVinciIS.dll?content=json"
CLASSES = ["BSVK25", "BSVK26"]
WD = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
OUT = Path(__file__).resolve().parents[1] / "plan.json"


def fmt_time(t):
    t = str(t or "")
    return f"{t[:2]}:{t[2:4]}" if len(t) >= 4 else t


def readable_stand(ts):
    parts = str(ts or "").strip().split()
    if len(parts) == 2 and len(parts[0]) == 8:
        d, t = parts
        return f"{d[6:8]}.{d[4:6]}.{d[0:4]}, {t[:2]}:{t[2:4]} Uhr"
    return " ".join(parts)


def holiday_dates(events):
    blocked = set()
    for e in events or []:
        if not e.get("noLessons"):
            continue
        if not e.get("wholeDay", True) and e.get("startTime") not in (None, "", "0000"):
            continue
        sd = str(e.get("startDate") or "")
        ed = str(e.get("endDate") or sd)
        if len(sd) != 8:
            continue
        start = datetime.strptime(sd, "%Y%m%d").date()
        end = datetime.strptime(ed, "%Y%m%d").date() if len(ed) == 8 else start
        if end > start:
            d = start
            while d < end:
                blocked.add(d.strftime("%Y%m%d"))
                d += timedelta(days=1)
        else:
            blocked.add(start.strftime("%Y%m%d"))
    return blocked


def week_start(d):
    return d - timedelta(days=d.weekday())


def is_cancelled(ch):
    cap = str(ch.get("caption") or "").casefold()
    if str(ch.get("cancelled") or "") == "lessonCancelled":
        return True
    return any(w in cap for w in ("fällt aus", "faellt aus", "entfall", "ausfall"))


def fetch():
    last = None
    for extra in ([], ["--resolve", f"{HOST}:80:{IP}"]):
        cmd = ["curl", "-sS", "-m", "90", "--retry", "2", *extra, URL]
        try:
            return json.loads(subprocess.check_output(cmd))
        except Exception as e:  # noqa
            last = e
    raise last


def main():
    payload = fetch()
    about = payload.get("about") or {}
    result = payload.get("result") or {}
    ds = result.get("displaySchedule") or {}
    lessons = ds.get("lessonTimes") or []
    events = ds.get("eventTimes") or []
    subj = {str(s.get("code")): s for s in (result.get("subjects") or [])}
    teach = {str(t.get("code")): t for t in (result.get("teachers") or [])}
    rooms = {str(r.get("code")): r for r in (result.get("rooms") or [])}
    blocked = holiday_dates(events)
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    today = now.date()
    weeks_meta = []
    for wi, label in [(0, "Diese Woche"), (1, "Nächste Woche")]:
        ws = week_start(today) + timedelta(days=7 * wi)
        days = []
        for i in range(5):
            d = ws + timedelta(days=i)
            key = d.strftime("%Y%m%d")
            days.append(
                {
                    "date": d.isoformat(),
                    "dateKey": key,
                    "weekdayShort": WD[d.weekday()],
                    "weekday": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag"][d.weekday()],
                    "label": f"{WD[d.weekday()]} {d.strftime('%d.%m.')}",
                    "isToday": d == today,
                    "holiday": key in blocked,
                    "lessons": [],
                }
            )
        weeks_meta.append({"id": ws.isoformat(), "label": label, "days": days})

    by = defaultdict(list)
    for lesson in lessons:
        codes = [str(c) for c in (lesson.get("classCodes") or [])]
        if not any(c in CLASSES for c in codes):
            continue
        start = str(lesson.get("startTime") or "")
        end = str(lesson.get("endTime") or "")
        ch = lesson.get("changes") if isinstance(lesson.get("changes"), dict) else None
        if ch and ch.get("changeType") == 6:
            continue
        subject_code = str(lesson.get("subjectCode") or "")
        teachers = lesson.get("teacherCodes") or []
        room_codes = lesson.get("roomCodes") or []
        caption = ""
        kind = "planned"
        cancelled = False
        absent = []
        reason = ""
        note = ""
        if ch:
            caption = str(ch.get("caption") or "")
            cancelled = is_cancelled(ch)
            kind = "cancelled" if cancelled else ("substitution" if "vertret" in caption.casefold() else "change")
            if ch.get("newTeacherCodes") is not None:
                teachers = ch.get("newTeacherCodes") or []
            if ch.get("newRoomCodes") is not None:
                room_codes = ch.get("newRoomCodes") or []
            absent = ch.get("absentTeacherCodes") or []
            reason = str(ch.get("reasonCode") or "")
            note = str(ch.get("information") or ch.get("note") or "")
            if ch.get("lessonTitle"):
                subject_code = str(ch.get("lessonTitle"))
        subj_name = (subj.get(subject_code) or {}).get("name") or lesson.get("courseTitle") or subject_code

        def names(codes, table):
            out = []
            for c in codes or []:
                c = str(c)
                out.append({"code": c, "name": (table.get(c) or {}).get("name") or c})
            return out

        item = {
            "start": fmt_time(start),
            "end": fmt_time(end),
            "time": f"{fmt_time(start)}-{fmt_time(end)}" if start else "",
            "subject": str(subj_name),
            "subjectCode": subject_code,
            "teachers": names(teachers, teach),
            "absentTeachers": names(absent, teach),
            "rooms": names(room_codes, rooms),
            "kind": kind,
            "badge": caption or ("Planmäßig" if kind == "planned" else "Änderung"),
            "cancelled": cancelled,
            "reason": reason,
            "note": note,
            "_start": start,
        }
        for ds_ in lesson.get("dates") or []:
            for c in codes:
                if c in CLASSES:
                    by[(c, ds_)].append(dict(item))

    stand = readable_stand(about.get("serverTimeStamp"))
    out = {
        "stand": stand,
        "etag": str(about.get("eTag") or ""),
        "fetchedAt": now.isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "classes": {},
    }
    for cls in CLASSES:
        cls_weeks = []
        for w in weeks_meta:
            days = []
            for day in w["days"]:
                items = sorted(by.get((cls, day["dateKey"]), []), key=lambda x: x.get("_start") or "")
                for it in items:
                    it.pop("_start", None)
                days.append(
                    {
                        **{k: v for k, v in day.items() if k != "lessons"},
                        "lessons": items,
                        "changeCount": sum(1 for it in items if it["kind"] != "planned"),
                    }
                )
            cls_weeks.append({"id": w["id"], "label": w["label"], "days": days})
        out["classes"][cls] = {"code": cls, "weeks": cls_weeks}

    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {OUT} stand={stand}", file=sys.stderr)


if __name__ == "__main__":
    main()
