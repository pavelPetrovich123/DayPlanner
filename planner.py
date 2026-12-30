"""CSP-планирование на пятиминутной сетке и экспорт календаря."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from time import monotonic
from uuid import uuid4

STEP = 5


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    duration: int
    start: int
    end: int
    priority: int
    resources: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    preferred: int | None = None
    preferred_resources: tuple[str, ...] = ()


@dataclass
class Result:
    starts: dict[str, int] | None
    score: int | None
    nodes: int
    complete: bool
    notes: list[str]


def clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_clock(text):
    hour, minute = map(int, text.strip().split(":"))
    if not (0 <= hour <= 24 and 0 <= minute < 60 and (hour < 24 or minute == 0)):
        raise ValueError("Введите время в формате ЧЧ:ММ.")
    value = hour * 60 + minute
    if value % STEP:
        raise ValueError("Время должно быть кратно пяти минутам.")
    return value


def topological(ids, predecessors):
    pending = dict.fromkeys(ids)
    ordered = []
    while pending:
        task = next((key for key in pending if not predecessors[key].intersection(pending)), None)
        if task is None:
            raise ValueError("Цикл зависимостей: " + ", ".join(pending))
        ordered.append(task)
        del pending[task]
    return ordered


def solve(tasks, seconds=4.0, node_limit=120_000):
    if not tasks:
        return Result(None, None, 0, True, ["Добавьте хотя бы одну задачу."])
    by_id = {t.id: t for t in tasks}
    pred = {t.id: set(t.after) for t in tasks}
    if len(by_id) != len(tasks) or any(set(t.after) - by_id.keys() for t in tasks):
        raise ValueError("Идентификаторы задач повторяются или зависимость отсутствует.")
    for t in tasks:
        if (not t.title.strip() or not 1 <= t.priority <= 5 or t.duration <= 0
                or not 0 <= t.start < t.end <= 1440
                or any(v % STEP for v in (t.start, t.end, t.duration))
                or (t.preferred is not None and (not 0 <= t.preferred < 1440 or t.preferred % STEP))):
            raise ValueError(f"Недопустимые параметры задачи «{t.title}».")
    try:
        order = topological(by_id, pred)
    except ValueError as error:
        names = [by_id[key].title for key in str(error).split(": ", 1)[1].split(", ")]
        return Result(None, None, 0, True, [
            "Цикл зависимостей затрагивает: " + ", ".join(names) + ".",
            "В редакторе снимите хотя бы одну связь, замыкающую цикл."])

    earliest = {}
    latest = {t.id: t.end - t.duration for t in tasks}
    for key in order:
        earliest[key] = max([by_id[key].start] +
                            [earliest[p] + by_id[p].duration for p in pred[key]])
    for key in reversed(order):
        for p in pred[key]:
            latest[p] = min(latest[p], latest[key] - by_id[p].duration)
    impossible = [key for key in order if earliest[key] > latest[key]]
    if impossible:
        notes = [f"«{by_id[key].title}»: ранний старт {clock(earliest[key])}, "
                 f"поздний допустимый старт {clock(latest[key])}."
                 if 0 <= latest[key] <= 1440 and earliest[key] <= 1440 else
                 f"«{by_id[key].title}»: длительность или цепочка зависимостей выходит за окно."
                 for key in impossible]
        notes.append("Расширьте окно указанных задач и их предшественников либо уменьшите длительность.")
        return Result(None, None, 0, True, notes)

    res = {t.id: set(t.resources) for t in tasks}
    for resource in sorted(set().union(*res.values())):
        uses = [t for t in tasks if resource in res[t.id]]
        windows = sorted({(t.start, t.end) for t in uses} |
                         {(min(t.start for t in uses), max(t.end for t in uses))})
        for start, end in windows:
            inside = [t for t in uses if start <= t.start and t.end <= end]
            need = sum(t.duration for t in inside)
            if need > end - start:
                return Result(None, None, 0, True, [
                    f"Ресурс «{resource}», {clock(start)}–{clock(end)}: нужно {need} мин, "
                    f"доступно {end-start} мин.",
                    "Задачи: " + ", ".join(t.title for t in inside) + ".",
                    f"Расширьте хотя бы одно окно, сократите суммарную нагрузку на {need-end+start} мин "
                    "или назначьте альтернативный ресурс."])

    neighbors = {key: set() for key in by_id}
    shared = set()
    soft_shared = {}
    for a in by_id:
        for b in by_id:
            if a == b:
                continue
            if res[a] & res[b]:
                shared.add((a, b))
            soft_a, soft_b = set(by_id[a].preferred_resources), set(by_id[b].preferred_resources)
            weight = (by_id[a].priority * len(soft_a & (res[b] | soft_b))
                      + by_id[b].priority * len(soft_b & (res[a] | soft_a)))
            if weight:
                soft_shared[a, b] = weight
            if (a, b) in shared or a in pred[b] or b in pred[a]:
                neighbors[a].add(b)

    def cost(key, start):
        task = by_id[key]
        desired = task.start if task.preferred is None else task.preferred
        return task.priority * abs(start - desired)

    domains = {key: sorted(range(earliest[key], latest[key] + 1, STEP),
                           key=lambda slot: (cost(key, slot), slot)) for key in by_id}
    best = None
    best_cost = float("inf")
    assigned = {}
    nodes = 0
    stopped = False
    emptied = set()
    deadline = monotonic() + seconds

    def compatible(a, x, b, y):
        a_end, b_end = x + by_id[a].duration, y + by_id[b].duration
        return ((a not in pred[b] or a_end <= y)
                and (b not in pred[a] or b_end <= x)
                and ((a, b) not in shared or a_end <= y or b_end <= x))

    def search(remaining, penalty):
        nonlocal best, best_cost, nodes, stopped
        if monotonic() >= deadline or nodes >= node_limit:
            stopped = True
            return
        nodes += 1
        if penalty + sum(cost(key, values[0]) for key, values in remaining.items()) >= best_cost:
            return
        if not remaining:
            best, best_cost = assigned.copy(), penalty
            return
        key = min(remaining, key=lambda a: (len(remaining[a]),
                  -len(neighbors[a].intersection(remaining)), -by_id[a].priority, a))
        for slot in remaining[key]:
            if penalty + cost(key, slot) >= best_cost:
                break
            filtered = {a: values for a, values in remaining.items() if a != key}
            for other in neighbors[key].intersection(filtered):
                values = [value for value in filtered[other] if compatible(key, slot, other, value)]
                if not values:
                    emptied.add(other)
                    break
                filtered[other] = values
            else:
                assigned[key] = slot
                soft_penalty = sum(
                    soft_shared.get((key, other), 0)
                    * max(0, min(slot + by_id[key].duration, value + by_id[other].duration)
                          - max(slot, value))
                    for other, value in assigned.items() if other != key)
                search(filtered, penalty + cost(key, slot) + soft_penalty)
                del assigned[key]
                if stopped:
                    return

    search(domains, 0)
    if best is not None:
        return Result(best, int(best_cost), nodes, not stopped, [])
    details = ["Лимит поиска исчерпан. Допустимый план пока не найден." if stopped
               else "Допустимый план с текущими жёсткими ограничениями отсутствует."]
    if emptied:
        details.append("При переборе заканчивались варианты у задач: " +
                       ", ".join(by_id[key].title for key in sorted(emptied)) + ".")
    details.append("Начните с расширения узких окон, проверьте зависимости и доступность общих ресурсов.")
    return Result(None, None, nodes, not stopped, details)


def critical_path(tasks, starts):
    """CPM по зависимостям и последовательности на каждом занятом ресурсе."""
    by_id = {t.id: t for t in tasks}
    pred = {t.id: set(t.after) for t in tasks}
    resources = sorted({r for t in tasks for r in t.resources})
    for resource in resources:
        keys = sorted((t.id for t in tasks if resource in t.resources), key=starts.__getitem__)
        for first, second in zip(keys, keys[1:]):
            pred[second].add(first)
    order = topological(by_id, pred)
    finish, parent = {}, {}
    for key in order:
        previous = max(sorted(pred[key]), key=finish.get, default=None)
        parent[key] = previous
        finish[key] = (finish[previous] if previous else 0) + by_id[key].duration
    last = max(order, key=finish.get)
    length = finish[last]
    path = []
    while last is not None:
        path.append(last)
        last = parent[last]
    return list(reversed(path)), length


def export_calendar(tasks, starts, day: date):
    def escape(value):
        return (value.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n")
                .replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;"))

    def fold(line):
        chunks, size = [], 0
        current = ""
        for char in line:
            width = len(char.encode("utf-8"))
            if size + width > 75:
                chunks.append(current)
                current, size = " ", 1
            current += char
            size += width
        return "\r\n".join(chunks + [current])

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = datetime.combine(day, time())
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DayPlanner//RU", "CALSCALE:GREGORIAN"]
    for t in sorted(tasks, key=lambda task: starts[task.id]):
        start = base + timedelta(minutes=starts[t.id])
        end = start + timedelta(minutes=t.duration)
        lines += ["BEGIN:VEVENT", f"UID:{uuid4().hex}@dayplanner.local", f"DTSTAMP:{stamp}",
                  f"DTSTART:{start:%Y%m%dT%H%M%S}", f"DTEND:{end:%Y%m%dT%H%M%S}",
                  "SUMMARY:" + escape(t.title), "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return ("\r\n".join(map(fold, lines)) + "\r\n").encode("utf-8")
