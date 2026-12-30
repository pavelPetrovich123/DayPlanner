"""Графический редактор распорядка дня."""

from dataclasses import asdict, replace
from datetime import date
import json
from pathlib import Path
import queue
from tempfile import NamedTemporaryFile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from planner import Task, clock, critical_path, export_calendar, parse_clock, solve

STORE = Path(__file__).with_name("tasks.json")
BG, WHITE, INK, MUTED = "#edf2f6", "#ffffff", "#173248", "#536b7d"
DARK, TEAL, BLUE = "#112f43", "#16796d", "#226695"


def label(parent, text="", size=11, bold=False, bg=WHITE, fg=INK, **options):
    return tk.Label(parent, text=text, bg=bg, fg=fg,
                    font=("Segoe UI", size, "bold" if bold else "normal"), **options)


def sample_tasks():
    return [
        Task("plan", "Утренний обзор", 30, 540, 630, 5, ("Я",), preferred=540),
        Task("write", "Подготовить отчёт", 95, 570, 780, 5, ("Я", "Ноутбук"), ("plan",), 570),
        Task("call", "Созвон с командой", 40, 660, 750, 4, ("Я",), ("write",), 675),
        Task("lunch", "Обед", 45, 720, 840, 3, ("Я",), preferred=750),
        Task("review", "Проверить правки", 60, 780, 960, 4, ("Я", "Ноутбук"), ("call",), 810),
        Task("backup", "Резервное копирование", 80, 600, 900, 2, ("Сервер",), preferred=640),
        Task("send", "Отправить отчёт", 25, 840, 1020, 5, ("Я",), ("review",), 885),
    ]


class TaskEditor:
    def __init__(self, app, original=None):
        self.app, self.original = app, original
        self.window = tk.Toplevel(app.root)
        self.window.title("Редактор задачи")
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.configure(bg=WHITE, padx=22, pady=16)
        label(self.window, "Редактор задачи", 17, True).grid(row=0, columnspan=2, sticky="w", pady=(0, 10))
        values = (
            ("Название", original.title if original else ""),
            ("Длительность, мин", original.duration if original else 30),
            ("Начало окна", clock(original.start) if original else "09:00"),
            ("Конец окна", clock(original.end) if original else "18:00"),
            ("Приоритет от 1 до 5", original.priority if original else 3),
            ("Обязательные ресурсы", ", ".join(original.resources) if original else "Я"),
            ("Желаемый старт", clock(original.preferred) if original and original.preferred is not None else ""),
            ("Желаемые ресурсы", ", ".join(original.preferred_resources) if original else ""),
        )
        self.inputs = []
        for row, (name, value) in enumerate(values, 1):
            label(self.window, name).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 16))
            entry = ttk.Entry(self.window, width=34)
            entry.insert(0, value)
            entry.grid(row=row, column=1, sticky="ew", pady=3)
            self.inputs.append(entry)
        label(self.window, "Предшественники", bold=True).grid(row=9, column=0, sticky="nw", pady=7)
        self.others = [task for task in app.tasks if not original or task.id != original.id]
        self.deps = tk.Listbox(self.window, height=5, selectmode="multiple", exportselection=False,
                               font=("Segoe UI", 10), relief="solid", borderwidth=1)
        self.deps.grid(row=9, column=1, sticky="ew", pady=7)
        for i, task in enumerate(self.others):
            self.deps.insert("end", task.title)
            if original and task.id in original.after:
                self.deps.selection_set(i)
        label(self.window, "Окно и длительность задаются с шагом 5 минут.\n"
              "Ресурсы перечисляются через запятую.", fg=MUTED, justify="left").grid(
                  row=10, columnspan=2, sticky="w", pady=(0, 9))
        ttk.Button(self.window, text="Сохранить задачу", style="Accent.TButton",
                   command=self.save).grid(row=11, column=1, sticky="e")
        self.inputs[0].focus_set()

    def save(self):
        try:
            title, duration, start, end, priority, resources, preferred, preferred_resources = (
                entry.get().strip() for entry in self.inputs)
            duration, priority = int(duration), int(priority)
            start, end = parse_clock(start), parse_clock(end)
            preferred = parse_clock(preferred) if preferred else None
            if (not title or not 1 <= priority <= 5 or duration <= 0 or duration % 5
                    or not start < end or preferred == 1440):
                raise ValueError("Укажите название, допустимое окно, длительность и приоритет.")
            aliases = {r.casefold(): r for t in self.app.tasks for r in t.resources + t.preferred_resources}

            def resource_list(value):
                return tuple(dict.fromkeys(aliases.setdefault(r.strip().casefold(), r.strip())
                                           for r in value.split(",") if r.strip()))

            resources = resource_list(resources)
            preferred_resources = tuple(r for r in resource_list(preferred_resources) if r not in resources)
            after = tuple(self.others[i].id for i in self.deps.curselection())
            identifier = self.original.id if self.original else uuid4().hex
            task = Task(identifier, title, duration, start, end, priority, resources, after,
                        preferred, preferred_resources)
        except ValueError as error:
            messagebox.showerror("Проверьте поля", str(error), parent=self.window)
            return
        self.app.save_task(task)
        self.window.destroy()


class PlannerApp:
    def __init__(self, root, storage=STORE):
        self.root, self.storage = root, storage
        self.tasks, self.result, self.chain = [], None, []
        self.events = queue.Queue()
        self.running = False
        root.title("Планировщик задач на день")
        root.geometry("1120x710")
        root.minsize(910, 610)
        root.configure(bg=BG)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 11), background=BG, foreground=INK)
        style.configure("TButton", padding=(11, 6), background="#e0eaf0")
        style.configure("Accent.TButton", background=TEAL, foreground=WHITE)
        style.map("Accent.TButton", background=[("active", "#10695d")],
                  foreground=[("active", WHITE)])
        style.configure("TNotebook.Tab", padding=(18, 8))
        style.configure("Treeview", background=WHITE, fieldbackground=WHITE, rowheight=32)
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"), padding=(6, 6))
        top = tk.Frame(root, bg=DARK, padx=24, pady=14)
        top.pack(fill="x")
        label(top, "Планировщик задач на день", 22, True, DARK, WHITE).pack(anchor="w")
        label(top, "Временные окна, зависимости и ресурсы", bg=DARK, fg="#c1d9e7").pack(anchor="w")
        controls = tk.Frame(root, bg=BG, padx=22, pady=12)
        controls.pack(fill="x")
        label(controls, "Дата для календаря", fg=MUTED, bg=BG).pack(side="left")
        self.day = tk.StringVar(value=date.today().isoformat())
        ttk.Entry(controls, textvariable=self.day, width=13).pack(side="left", padx=8)
        self.run_button = ttk.Button(controls, text="Построить план", style="Accent.TButton", command=self.start)
        self.run_button.pack(side="right")
        self.export_button = ttk.Button(controls, text="Экспорт iCal…", command=self.export, state="disabled")
        self.export_button.pack(side="right", padx=8)
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=22, pady=(0, 8))
        self.editor, self.schedule, self.analysis = [
            tk.Frame(self.tabs, bg=WHITE, padx=16, pady=14) for _ in range(3)]
        for name, tab in (("Задачи и ограничения", self.editor), ("Диаграмма Ганта", self.schedule),
                          ("Критический путь и конфликты", self.analysis)):
            self.tabs.add(tab, text=name)
        self.status = tk.StringVar(value="Добавьте задачи или загрузите пример.")
        label(root, textvariable=self.status, fg=BLUE, bg=BG).pack(anchor="w", padx=24, pady=(0, 10))
        self.editor_widgets()
        self.schedule_widgets()
        self.analysis_title = label(self.analysis, "Результаты анализа", 17, True)
        self.analysis_title.pack(anchor="w", pady=(0, 10))
        self.analysis_text = tk.Text(self.analysis, bg=WHITE, fg=INK, relief="flat",
                                     font=("Segoe UI", 12), wrap="word", padx=6, pady=6)
        self.analysis_text.pack(fill="both", expand=True)
        self.analysis_text.tag_configure("heading", font=("Segoe UI", 13, "bold"), foreground=TEAL)
        self.load()
        self.refresh()

    def editor_widgets(self):
        actions = tk.Frame(self.editor, bg=WHITE)
        actions.pack(fill="x", pady=(0, 10))
        self.edit_controls = []
        for title, action in (("Добавить задачу", lambda: TaskEditor(self)), ("Изменить", self.edit),
                              ("Удалить", self.remove), ("Загрузить пример", self.example)):
            button = ttk.Button(actions, text=title, command=action)
            button.pack(side="left", padx=(0, 7))
            self.edit_controls.append(button)
        columns = ("title", "duration", "window", "priority", "resources", "after", "preferred")
        self.tree = ttk.Treeview(self.editor, columns=columns, show="headings", selectmode="browse")
        headings = ("Задача", "Мин", "Жёсткое окно", "Приоритет", "Ресурсы", "После задач", "Желаемый старт")
        for key, title, width in zip(columns, headings, (200, 55, 121, 84, 125, 165, 132)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=45, stretch=key in ("title", "after"))
        scroll = ttk.Scrollbar(self.editor, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _: self.edit())
        label(self.editor, "Обязательные ресурсы исключают пересечения. Желаемые отмечены знаком ~. "
              "Укажите «Я» для личных дел.", fg=MUTED).pack(anchor="w", pady=(9, 0))

    def schedule_widgets(self):
        label(self.schedule, "Распорядок дня", 17, True).pack(anchor="w")
        label(self.schedule, "Зелёный — задача на критическом пути, синий — остальные задачи.",
              fg=MUTED).pack(anchor="w", pady=(4, 8))
        panel = tk.Frame(self.schedule, bg=WHITE)
        panel.pack(fill="both", expand=True)
        self.gantt = tk.Canvas(panel, bg=WHITE, highlightthickness=0)
        scroll = ttk.Scrollbar(panel, command=self.gantt.yview)
        scroll.pack(side="right", fill="y")
        self.gantt.configure(yscrollcommand=scroll.set)
        self.gantt.pack(fill="both", expand=True)
        self.gantt.bind("<Configure>", lambda _: self.draw_gantt())

    def load(self):
        if self.storage is not None and self.storage.exists():
            try:
                stored = json.loads(self.storage.read_text(encoding="utf-8"))
                self.tasks = [Task(**{**row, "resources": tuple(row["resources"]),
                                      "preferred_resources": tuple(row.get("preferred_resources", ())),
                                      "after": tuple(row["after"])}) for row in stored]
            except (OSError, ValueError, TypeError, KeyError) as error:
                self.status.set(f"Не удалось загрузить сохранённые задачи: {error}")

    def persist(self):
        if self.storage is None:
            return
        temp = None
        try:
            with NamedTemporaryFile(dir=self.storage.parent, delete=False, mode="w", encoding="utf-8") as file:
                temp = Path(file.name)
                json.dump([asdict(t) for t in self.tasks], file, ensure_ascii=False, indent=2)
            temp.replace(self.storage)
        except OSError as error:
            self.status.set(f"Не удалось сохранить задачи: {error}")
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def refresh(self):
        self.result, self.chain = None, []
        self.export_button.configure(state="disabled")
        self.tree.delete(*self.tree.get_children())
        names = {t.id: t.title for t in self.tasks}
        for task in self.tasks:
            self.tree.insert("", "end", iid=task.id, values=(
                task.title, task.duration, f"{clock(task.start)}–{clock(task.end)}", task.priority,
                ", ".join(task.resources + tuple("~"+r for r in task.preferred_resources)),
                ", ".join(names.get(p, "?") for p in task.after),
                clock(task.preferred) if task.preferred is not None else "—"))
        self.draw_gantt()
        self.show_analysis([("Результаты анализа", "Нажмите «Построить план».")])

    def save_task(self, task):
        self.tasks = [item for item in self.tasks if item.id != task.id] + [task]
        self.refresh()
        self.tree.selection_set(task.id)
        self.status.set("Задачи обновлены. Постройте новый план.")
        self.persist()

    def selected(self):
        selection = self.tree.selection()
        return next((t for t in self.tasks if selection and t.id == selection[0]), None)

    def edit(self):
        task = self.selected()
        if task and not self.running:
            TaskEditor(self, task)

    def remove(self):
        task = self.selected()
        if task and messagebox.askyesno("Удалить задачу", f"Удалить «{task.title}» и связанные зависимости?",
                                       parent=self.root):
            self.tasks = [replace(t, after=tuple(p for p in t.after if p != task.id))
                          for t in self.tasks if t.id != task.id]
            self.refresh()
            self.status.set("Задача удалена.")
            self.persist()

    def example(self):
        if self.tasks and not messagebox.askyesno("Загрузить пример", "Заменить текущий список примером?",
                                                 parent=self.root):
            return
        self.tasks = sample_tasks()
        self.refresh()
        self.status.set("Пример загружен. Нажмите «Построить план».")
        self.persist()

    def start(self):
        if self.running:
            return
        self.running = True
        self.run_button.configure(state="disabled")
        for button in self.edit_controls:
            button.configure(state="disabled")
        self.status.set("Поиск расписания…")
        tasks = list(self.tasks)

        def worker():
            try:
                self.events.put(solve(tasks))
            except ValueError as error:
                self.events.put(str(error))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(70, self.poll)

    def poll(self):
        if self.events.empty():
            self.root.after(70, self.poll)
            return
        self.running = False
        self.run_button.configure(state="normal")
        for button in self.edit_controls:
            button.configure(state="normal")
        outcome = self.events.get()
        if isinstance(outcome, str):
            self.status.set(outcome)
            return
        self.present(outcome)

    def present(self, result):
        self.result, self.chain = result, []
        self.export_button.configure(state="disabled")
        if result.starts is None:
            self.show_analysis([("Как устранить конфликт", "\n\n".join(result.notes))])
            self.status.set("План не построен. Проверьте раздел конфликтов.")
            self.tabs.select(self.analysis)
        else:
            self.chain, duration = critical_path(self.tasks, result.starts)
            names = {t.id: t.title for t in self.tasks}
            quality = "Оптимум доказан" if result.complete else "Лучший найденный план за отведённое время"
            self.show_analysis([
                ("Критический путь", " → ".join(names[key] for key in self.chain) +
                 f"\n\nДлительность цепочки: {duration} мин."),
                ("Что учитывает расчёт", "Явные зависимости и порядок выполнения на общих ресурсах. "
                 "Длительность цепочки складывается из длительностей задач. Паузы между окнами видны на диаграмме."),
                ("Результат поиска", f"{quality}. Штраф за отклонения: {result.score}. "
                 f"Посещено узлов: {result.nodes}.")])
            self.status.set(f"Запланировано задач: {len(result.starts)}. {quality}.")
            self.export_button.configure(state="normal")
            self.tabs.select(self.schedule)
        self.draw_gantt()

    def show_analysis(self, sections):
        self.analysis_text.configure(state="normal")
        self.analysis_text.delete("1.0", "end")
        for heading, content in sections:
            self.analysis_text.insert("end", heading + "\n", "heading")
            self.analysis_text.insert("end", content + "\n\n")
        self.analysis_text.configure(state="disabled")

    def draw_gantt(self):
        c = self.gantt
        c.delete("all")
        c.yview_moveto(0)
        if self.result is None or self.result.starts is None:
            c.create_text(16, 25, anchor="w", text="Здесь появится расписание после расчёта.", fill=MUTED)
            return
        starts = self.result.starts
        tasks = sorted(self.tasks, key=lambda task: starts[task.id])
        first = min(starts.values()) // 60 * 60
        last = min(1440, ((max(starts[t.id]+t.duration for t in tasks)+59)//60)*60)
        width = max(600, c.winfo_width())
        height = 50 + len(tasks)*43
        left, right = 218, width-25

        def x(minutes):
            return left + (minutes-first)*(right-left)/(last-first)

        step = 60 if last-first <= 720 else 120
        for minute in range(first, last+1, step):
            c.create_line(x(minute), 28, x(minute), height, fill="#dbe6ed")
            c.create_text(x(minute), 17, text=clock(minute), fill=MUTED, font=("Segoe UI", 9))
        for i, t in enumerate(tasks):
            y = 44+i*43
            start, end = starts[t.id], starts[t.id]+t.duration
            name = t.title if len(t.title) < 27 else t.title[:25]+"…"
            c.create_text(8, y+1, anchor="w", text=name, fill=INK, font=("Segoe UI", 10, "bold"))
            c.create_text(8, y+17, anchor="w", text=f"{clock(start)}–{clock(end)}", fill=MUTED)
            c.create_rectangle(x(start), y-3, x(end), y+20,
                               fill=TEAL if t.id in self.chain else BLUE, outline="")
        c.configure(scrollregion=(0, 0, width, height))

    def export(self):
        if self.result is None or self.result.starts is None:
            return
        try:
            day = date.fromisoformat(self.day.get().strip())
            if day.isoformat() != self.day.get().strip():
                raise ValueError
        except ValueError:
            messagebox.showerror("Дата", "Введите дату календаря в формате ГГГГ-ММ-ДД.", parent=self.root)
            return
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".ics",
                                            filetypes=[("Календарь iCal", "*.ics")],
                                            initialfile=f"План-{day}.ics")
        if path:
            try:
                Path(path).write_bytes(export_calendar(self.tasks, self.result.starts, day))
                self.status.set(f"Календарь сохранён: {Path(path).name}")
            except OSError as error:
                messagebox.showerror("Экспорт", str(error), parent=self.root)


if __name__ == "__main__":
    root = tk.Tk()
    PlannerApp(root)
    root.mainloop()
