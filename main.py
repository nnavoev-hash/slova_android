# ================= Игра «Слова» (Kivy, Android + ПК) =================
# Режимы: один смартфон (локально) и Bluetooth (ведущий / игрок).
from kivy.app import App
from kivy.uix.screenmanager import ScreenManager, Screen
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.gridlayout import GridLayout
from kivy.uix.label import Label
from kivy.uix.button import Button
from kivy.uix.textinput import TextInput
from kivy.uix.scrollview import ScrollView
from kivy.clock import Clock
from kivy.core.window import Window
import random, threading, json, queue

Window.clearcolor = (0.08, 0.09, 0.12, 1)

# ================== Запрос разрешений Bluetooth ==================
try:
    from android.permissions import request_permissions, Permission
    ANDROID = True
except ImportError:
    ANDROID = False

def request_bt_permissions(callback):
    """Запросить разрешения Bluetooth. На ПК и Android < 12 — сразу вызывает callback."""
    if not ANDROID:
        callback()
        return
    try:
        from jnius import autoclass
        sdk = autoclass("android.os.Build$VERSION").SDK_INT
    except Exception:
        sdk = 0
    if sdk < 31:
        # На Android 11 и ниже BLUETOOTH/BLUETOOTH_ADMIN выдаются при установке.
        callback()
        return
    perms = []
    for n in ("BLUETOOTH_SCAN", "BLUETOOTH_CONNECT"):
        perms.append(getattr(Permission, n, None) or f"android.permission.{n}")
    def _on_result(permissions, grants):
        # grants — список bool; если хоть одно не дано, предупреждаем
        if all(grants):
            callback()
        else:
            App.get_running_app().show_toast(
                "Нужны разрешения Bluetooth для работы режима")
    request_permissions(perms, _on_result)


# ================== Общая модель ==================
class GameState:
    def __init__(self):
        self.players = []
        self.teams = {1: {"name": "Команда A", "score": 0},
                      2: {"name": "Команда B", "score": 0}}
        self.round = 1
        self.turn_index = 0
        self.time_left = 30
        self.current_word = None
        self.available_words = []
        self.used_words = set()

    def reset_round_words(self):
        all_words = []
        for p in self.players:
            for w in p["words"]:
                all_words.append((w, p["name"]))
        random.shuffle(all_words)
        self.available_words = all_words
        self.used_words = set()

    def remaining(self):
        return [w for w in self.available_words if w[0] not in self.used_words]


# ================== Транспорт: локальный ==================
class LocalTransport:
    def __init__(self, app):
        self.app = app

    def broadcast(self, msg):
        # Локальная игра: все экраны в одном процессе, рассылка не нужна.
        pass

    def send_to_player(self, player_name, msg):
        pass

    def stop(self):
        pass


# ================== Транспорт: Bluetooth ==================
class BluetoothTransport:
    """RFCOMM-транспорт: ведущий — сервер, игрок — клиент.

    Сообщения — JSON-строки, по одному на строку ('\\n' в конце).
    Сокеты и чтение/запись работают в фоновых потоках, UI не блокируется.
    """
    UUID = "00001101-0000-1000-8000-00805F9B34FB"

    def __init__(self, app, role="host", mac=None):
        self.app = app
        self.role = role
        self.mac = mac
        self.sock = None          # клиент: сокет к ведущему
        self.server_sock = None   # ведущий: слушающий сокет
        self.clients = {}         # ведущий: conn -> {"name": str|None, "out": OutputStream}
        self.running = False
        self._lock = threading.Lock()
        self._outq = queue.Queue()
        self._client_out = None

    # ---------- отправка ----------
    def broadcast(self, msg):
        self._outq.put((None, msg))

    def send_to_player(self, player_name, msg):
        self._outq.put((player_name, msg))

    def _targets(self, target):
        if self.role == "client":
            if self.sock is not None and self._client_out is not None:
                return [self.sock]
            return []
        with self._lock:
            if target is None:
                return list(self.clients.keys())
            return [c for c, info in self.clients.items() if info["name"] == target]

    def _out_for(self, conn):
        if self.role == "client":
            return self._client_out
        with self._lock:
            info = self.clients.get(conn)
        if info is None:
            raise KeyError("client is gone")
        return info["out"]

    def _writer_loop(self):
        while True:
            item = self._outq.get()
            if item is None:
                return
            target, msg = item
            data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
            for conn in self._targets(target):
                try:
                    out = self._out_for(conn)
                    out.write(data)
                    out.flush()
                except Exception:
                    if self.role == "host":
                        self._drop_client(conn)

    # ---------- чтение ----------
    def _start_reader(self, conn, host_side):
        def run():
            try:
                from jnius import autoclass
                BufferedReader = autoclass("java.io.BufferedReader")
                InputStreamReader = autoclass("java.io.InputStreamReader")
                reader = BufferedReader(InputStreamReader(conn.getInputStream(), "utf-8"))
                while self.running:
                    line = reader.readLine()
                    if line is None:
                        break
                    line = str(line).strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if host_side and msg.get("type") == "register":
                        name = (msg.get("name") or "").strip()
                        with self._lock:
                            if conn in self.clients:
                                self.clients[conn]["name"] = name
                    Clock.schedule_once(lambda dt, m=msg: self.app.on_net_message(m), 0)
            except Exception:
                pass
            finally:
                if host_side:
                    self._drop_client(conn)
                else:
                    Clock.schedule_once(lambda dt: self.app.on_bt_disconnected(), 0)
        threading.Thread(target=run, daemon=True).start()

    def _drop_client(self, conn):
        with self._lock:
            info = self.clients.pop(conn, None)
        try:
            conn.close()
        except Exception:
            pass
        if info is not None:
            Clock.schedule_once(lambda dt: self.app.on_bt_clients_changed(), 0)

    # ---------- ведущий ----------
    def start_host(self):
        if self.role != "host" or self.running:
            return
        self.running = True
        threading.Thread(target=self._writer_loop, daemon=True).start()
        threading.Thread(target=self._host_loop, daemon=True).start()

    def _host_loop(self):
        try:
            from jnius import autoclass
            adapter = autoclass("android.bluetooth.BluetoothAdapter").getDefaultAdapter()
            if adapter is None or not adapter.isEnabled():
                self.running = False
                self._toast("Bluetooth выключен")
                Clock.schedule_once(lambda dt: self.app.on_bt_connect_failed(), 0)
                return
            uuid = autoclass("java.util.UUID").fromString(self.UUID)
            try:
                self.server_sock = adapter.listenUsingInsecureRfcommWithServiceRecord(
                    "SlovaGame", uuid)
            except Exception:
                self.server_sock = adapter.listenUsingRfcommWithServiceRecord(
                    "SlovaGame", uuid)
            while self.running:
                try:
                    conn = self.server_sock.accept()
                except Exception:
                    break
                out = conn.getOutputStream()
                with self._lock:
                    self.clients[conn] = {"name": None, "out": out}
                self._start_reader(conn, host_side=True)
                Clock.schedule_once(lambda dt: self.app.on_bt_clients_changed(), 0)
        except Exception as e:
            self.running = False
            self._toast(f"BT сервер: {e}")

    # ---------- клиент ----------
    def connect_client(self):
        if self.role != "client" or self.running:
            return
        self.running = True
        threading.Thread(target=self._client_loop, daemon=True).start()

    def _client_loop(self):
        try:
            from jnius import autoclass
            adapter = autoclass("android.bluetooth.BluetoothAdapter").getDefaultAdapter()
            if adapter is None or not adapter.isEnabled():
                raise RuntimeError("Bluetooth выключен")
            device = adapter.getRemoteDevice(self.mac)
            uuid = autoclass("java.util.UUID").fromString(self.UUID)
            try:
                adapter.cancelDiscovery()
            except Exception:
                pass
            sock = None
            try:
                sock = device.createInsecureRfcommSocketToServiceRecord(uuid)
                sock.connect()
            except Exception:
                try:
                    if sock is not None:
                        sock.close()
                except Exception:
                    pass
                sock = device.createRfcommSocketToServiceRecord(uuid)
                sock.connect()
            self.sock = sock
            self._client_out = sock.getOutputStream()
            threading.Thread(target=self._writer_loop, daemon=True).start()
            self._start_reader(sock, host_side=False)
            Clock.schedule_once(lambda dt: self.app.on_bt_connected(), 0)
        except Exception as e:
            self.running = False
            self._toast(f"BT клиент: {e}")
            Clock.schedule_once(lambda dt: self.app.on_bt_connect_failed(), 0)

    # ---------- общее ----------
    def _toast(self, text):
        Clock.schedule_once(lambda dt: self.app.show_toast(text), 0)

    def stop(self):
        self.running = False
        self._outq.put(None)
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass
        try:
            if self.server_sock:
                self.server_sock.close()
        except Exception:
            pass
        with self._lock:
            conns = list(self.clients.keys())
            self.clients.clear()
        for c in conns:
            try:
                c.close()
            except Exception:
                pass
        self.sock = None
        self.server_sock = None
        self._client_out = None


# ================== Экраны ==================
class ModeScreen(Screen):
    def __init__(self, **kw):
        super().__init__(**kw)
        layout = BoxLayout(orientation="vertical", padding=30, spacing=20)
        layout.add_widget(Label(text="Игра «Слова»", font_size=34, bold=True))
        layout.add_widget(Label(text="Выберите режим", font_size=18))

        b1 = Button(text="Один смартфон", size_hint=(1, None), height=70,
                    background_color=(0.3, 0.7, 0.4, 1))
        b1.bind(on_press=lambda *a: setattr(self.manager, "current", "local_setup"))
        layout.add_widget(b1)

        b2 = Button(text="Bluetooth (ведущий)", size_hint=(1, None), height=70,
                    background_color=(0.2, 0.6, 0.9, 1))
        b2.bind(on_press=lambda *a: self.start_bt_host())
        layout.add_widget(b2)

        b3 = Button(text="Bluetooth (игрок)", size_hint=(1, None), height=70,
                    background_color=(0.6, 0.4, 0.8, 1))
        b3.bind(on_press=self.go_bt_client)
        layout.add_widget(b3)

        self.add_widget(layout)

    def go_bt_client(self, *a):
        app = App.get_running_app()
        app.my_name = None
        self.manager.current = "bt_client_connect"

    def start_bt_host(self):
        """Спрашиваем разрешения и только потом запускаем сервер"""
        def _do():
            app = App.get_running_app()
            app.my_name = None
            app.state = GameState()
            app.transport = BluetoothTransport(app, role="host")
            app.transport.start_host()
            self.manager.current = "bt_host_wait"
        request_bt_permissions(_do)


# ---------- Локальный режим ----------
class LocalSetupScreen(Screen):
    def __init__(self, **kw):
        super().__init__(**kw)
        layout = BoxLayout(orientation="vertical", padding=20, spacing=15)
        layout.add_widget(Label(text="Локальный режим", font_size=26, bold=True))
        layout.add_widget(Label(text="Сколько игроков?", font_size=18))
        self.count_input = TextInput(hint_text="2–8", multiline=False,
                                     input_filter="int", size_hint=(1, None), height=60)
        layout.add_widget(self.count_input)
        btn = Button(text="Далее", size_hint=(1, None), height=60,
                     background_color=(0.3, 0.7, 0.4, 1))
        btn.bind(on_press=self.go_players)
        layout.add_widget(btn)
        self.add_widget(layout)

    def go_players(self, *a):
        try:
            n = int(self.count_input.text)
            if n < 2 or n > 8:
                raise ValueError
        except ValueError:
            self.count_input.text = ""
            return
        app = App.get_running_app()
        app.state = GameState()
        app.local_n = n
        app.transport = LocalTransport(app)
        self.manager.current = "local_players"


class LocalPlayersScreen(Screen):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.rows = []

    def on_enter(self):
        self.clear_widgets()
        app = App.get_running_app()
        n = app.local_n
        layout = BoxLayout(orientation="vertical", padding=15, spacing=10)
        layout.add_widget(Label(text="Игроки и команды", font_size=22))

        scroll = ScrollView(size_hint=(1, 0.8))
        grid = GridLayout(cols=1, spacing=10, size_hint_y=None)
        grid.bind(minimum_height=grid.setter("height"))
        self.rows = []
        for i in range(n):
            row = BoxLayout(size_hint_y=None, height=60, spacing=8)
            ti = TextInput(hint_text=f"Игрок {i+1}", multiline=False)
            row.add_widget(ti)
            team = 1 if i % 2 == 0 else 2
            btn = Button(text="A ←" if team == 1 else "→ B", size_hint=(0.4, 1))
            btn.team = team
            btn.bind(on_press=lambda b: self._toggle(b))
            row.add_widget(btn)
            grid.add_widget(row)
            self.rows.append((ti, btn))
        scroll.add_widget(grid)
        layout.add_widget(scroll)

        btn_next = Button(text="Далее", size_hint=(1, None), height=60,
                          background_color=(0.3, 0.7, 0.4, 1))
        btn_next.bind(on_press=self.go_teams)
        layout.add_widget(btn_next)
        self.add_widget(layout)

    def _toggle(self, btn):
        btn.team = 2 if btn.team == 1 else 1
        btn.text = "A ←" if btn.team == 1 else "→ B"

    def go_teams(self, *a):
        app = App.get_running_app()
        players = []
        for i, (ti, btn) in enumerate(self.rows):
            players.append({"name": ti.text.strip() or f"Игрок {i+1}",
                            "team": btn.team, "score": 0, "words": []})
        if not any(p["team"] == 1 for p in players) or not any(p["team"] == 2 for p in players):
            app.show_toast("В каждой команде должен быть хотя бы один")
            return
        app.state.players = players
        self.manager.current = "local_teams"


class LocalTeamsScreen(Screen):
    def on_enter(self):
        self.clear_widgets()
        s = App.get_running_app().state
        layout = BoxLayout(orientation="vertical", padding=20, spacing=12)
        layout.add_widget(Label(text="Названия команд", font_size=24))
        layout.add_widget(Label(text="Команда A", font_size=18, bold=True))
        self.name_a = TextInput(text=s.teams[1]["name"], multiline=False,
                                size_hint=(1, None), height=55)
        layout.add_widget(self.name_a)
        layout.add_widget(Label(text="Команда B", font_size=18, bold=True))
        self.name_b = TextInput(text=s.teams[2]["name"], multiline=False,
                                size_hint=(1, None), height=55)
        layout.add_widget(self.name_b)
        btn = Button(text="К вводу слов", size_hint=(1, None), height=60,
                     background_color=(0.3, 0.7, 0.4, 1))
        btn.bind(on_press=self.save)
        layout.add_widget(btn)
        self.add_widget(layout)

    def save(self, *a):
        app = App.get_running_app()
        app.state.teams[1]["name"] = self.name_a.text.strip() or "Команда A"
        app.state.teams[2]["name"] = self.name_b.text.strip() or "Команда B"
        self.manager.current = "local_words"


class LocalWordsScreen(Screen):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.idx = 0
        self.inputs = []

    def on_enter(self):
        self.idx = 0
        self.show()

    def show(self):
        self.clear_widgets()
        app = App.get_running_app()
        if self.idx >= len(app.state.players):
            self.manager.current = "local_game_intro"
            return
        p = app.state.players[self.idx]
        team = app.state.teams[p["team"]]["name"]
        layout = BoxLayout(orientation="vertical", padding=12, spacing=6)
        layout.add_widget(Label(text=f"{p['name']} ({team})", font_size=20,
                                size_hint=(1, None), height=32))
        layout.add_widget(Label(text="Введите 5 слов:", font_size=15,
                                size_hint=(1, None), height=24))
        bottom = BoxLayout(orientation="vertical", spacing=8, size_hint=(1, 1))
        self.inputs = []
        for i in range(5):
            ti = TextInput(hint_text=f"Слово {i+1}", multiline=False,
                           font_size=22, size_hint=(1, 1))
            self.inputs.append(ti)
            bottom.add_widget(ti)
        btn = Button(text="Сохранить", size_hint=(1, None), height=60,
                     background_color=(0.3, 0.7, 0.4, 1))
        btn.bind(on_press=self.save)
        bottom.add_widget(btn)
        layout.add_widget(bottom)
        self.add_widget(layout)

    def save(self, *a):
        app = App.get_running_app()
        words = [ti.text.strip().lower() for ti in self.inputs if ti.text.strip()]
        if len(words) < 5:
            app.show_toast("Нужно 5 слов")
            return
        app.state.players[self.idx]["words"] = words
        self.idx += 1
        self.show()


class LocalGameIntroScreen(Screen):
    def on_enter(self):
        self.clear_widgets()
        app = App.get_running_app()
        s = app.state
        s.round = 1
        s.turn_index = 0
        s.teams[1]["score"] = 0
        s.teams[2]["score"] = 0
        for p in s.players:
            p["score"] = 0
        s.reset_round_words()
        layout = BoxLayout(orientation="vertical", padding=20, spacing=15)
        layout.add_widget(Label(text="Раунд 1", font_size=30, bold=True))
        layout.add_widget(Label(
            text="Начать — таймер. Стоп — пауза. Следующий — передать ход.",
            font_size=14, halign="center"))
        btn = Button(text="Начать раунд", size_hint=(1, None), height=60,
                     background_color=(0.3, 0.7, 0.4, 1))
        btn.bind(on_press=self.start_game)
        layout.add_widget(btn)
        self.add_widget(layout)

    def start_game(self, *a):
        app = App.get_running_app()
        if not isinstance(getattr(app, "transport", None), (LocalTransport, BluetoothTransport)):
            app.transport = LocalTransport(app)
        self.manager.current = "local_game"


class GameView(Screen):
    """Экран ведущего: локальная игра на одном устройстве или хост по Bluetooth."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.timer_event = None
        self.running = False
        self.time_left = 30
        self.current_player = None
        self.word = None
        self.state = None

    def on_enter(self):
        self.clear_widgets()
        app = App.get_running_app()
        self.state = app.state
        layout = BoxLayout(orientation="vertical", padding=15, spacing=10)
        self.header = Label(text="", font_size=18)
        layout.add_widget(self.header)
        self.timer_label = Label(text="00:30", font_size=42, bold=True)
        layout.add_widget(self.timer_label)
        self.word_label = Label(text="—", font_size=36, bold=True)
        layout.add_widget(self.word_label)
        self.status = Label(text="", font_size=15)
        layout.add_widget(self.status)

        row1 = BoxLayout(size_hint=(1, None), height=65, spacing=10)
        self.btn_start = Button(text="Начать", font_size=20,
                                background_color=(0.2, 0.6, 0.9, 1))
        self.btn_start.bind(on_press=self.on_start)
        row1.add_widget(self.btn_start)
        self.btn_stop = Button(text="Стоп", font_size=20,
                               background_color=(0.7, 0.5, 0.2, 1))
        self.btn_stop.bind(on_press=self.on_stop)
        row1.add_widget(self.btn_stop)
        layout.add_widget(row1)

        row2 = BoxLayout(size_hint=(1, None), height=65, spacing=10)
        self.btn_guessed = Button(text="Угадал", font_size=20,
                                  background_color=(0.2, 0.7, 0.3, 1))
        self.btn_guessed.bind(on_press=self.on_guessed)
        row2.add_widget(self.btn_guessed)
        self.btn_next = Button(text="Следующий", font_size=20,
                               background_color=(0.5, 0.4, 0.8, 1))
        self.btn_next.bind(on_press=self.on_next)
        row2.add_widget(self.btn_next)
        layout.add_widget(row2)

        self.add_widget(layout)
        self.setup_local_turn()

    def on_leave(self):
        if self.timer_event:
            self.timer_event.cancel()
            self.timer_event = None
        self.running = False

    # ---------- отправка по Bluetooth (только если ведущий по BT) ----------
    def _bt(self):
        t = getattr(App.get_running_app(), "transport", None)
        if isinstance(t, BluetoothTransport) and t.role == "host":
            return t
        return None

    def _send(self, msg):
        t = self._bt()
        if t:
            t.broadcast(msg)

    def _send_to_player(self, name, msg):
        t = self._bt()
        if t:
            t.send_to_player(name, msg)

    def _teams_payload(self):
        s = self.state
        return {str(k): {"name": s.teams[k]["name"], "score": s.teams[k]["score"]}
                for k in (1, 2)}

    # ---------- ход и таймер ----------
    def setup_local_turn(self):
        s = self.state
        if not s.remaining():
            self.end_round()
            return
        self.current_player = s.players[s.turn_index % len(s.players)]
        self.time_left = 30
        self.running = False
        if self.timer_event:
            self.timer_event.cancel()
            self.timer_event = None
        self.timer_label.text = "00:30"
        self.header.text = (f"Раунд {s.round} | Ход: {self.current_player['name']} "
                            f"({s.teams[self.current_player['team']]['name']}) | "
                            f"{s.teams[1]['name']} {s.teams[1]['score']} : "
                            f"{s.teams[2]['score']} {s.teams[2]['name']}")
        self.btn_guessed.disabled = True
        self.btn_start.disabled = False
        self.btn_stop.disabled = True
        self._send({"type": "turn", "round": s.round,
                    "player": self.current_player["name"],
                    "team": s.teams[self.current_player["team"]]["name"],
                    "time": self.time_left,
                    "teams": self._teams_payload()})
        self.pick_word()

    def pick_word(self):
        s = self.state
        rem = s.remaining()
        if not rem:
            self.word = None
            self.word_label.text = "—"
            if self.current_player:
                self._send_to_player(self.current_player["name"],
                                     {"type": "word", "word": None})
            return
        w, author = random.choice(rem)
        self.word = w
        self.word_label.text = w
        self.status.text = f"Слово игрока: {author}"
        if self.current_player:
            self._send_to_player(self.current_player["name"],
                                 {"type": "word", "word": w})

    def on_start(self, *a):
        if self.running or self.current_player is None:
            return
        self.running = True
        self.btn_start.disabled = True
        self.btn_stop.disabled = False
        self.btn_guessed.disabled = False
        if self.timer_event:
            self.timer_event.cancel()
        self.timer_event = Clock.schedule_interval(self.tick, 1)
        self._send({"type": "timer", "time": self.time_left})

    def tick(self, dt):
        self.time_left -= 1
        self._send({"type": "timer", "time": self.time_left})
        if self.time_left <= 0:
            self.timer_label.text = "00:00"
            self.running = False
            self.btn_guessed.disabled = True
            self.btn_stop.disabled = True
            self.btn_start.disabled = True
            self._send({"type": "time_up"})
            return False
        self.timer_label.text = f"00:{self.time_left:02d}"

    def on_stop(self, *a):
        if not self.running:
            return
        if self.timer_event:
            self.timer_event.cancel()
            self.timer_event = None
        self.running = False
        self.btn_stop.disabled = True
        self.btn_guessed.disabled = True
        self.btn_start.disabled = False
        self._send({"type": "stopped", "time": self.time_left})

    def on_guessed(self, *a):
        if not self.running or self.word is None:
            return
        s = self.state
        s.used_words.add(self.word)
        self.current_player["score"] += 1
        s.teams[self.current_player["team"]]["score"] += 1
        self._send({"type": "scores", "round": s.round,
                    "teams": self._teams_payload()})
        self.pick_word()
        if self.word is None:
            self.on_stop()

    def on_next(self, *a):
        if self.timer_event:
            self.timer_event.cancel()
            self.timer_event = None
        self.running = False
        s = self.state
        if not s.remaining():
            self.end_round()
            return
        s.turn_index += 1
        self.setup_local_turn()

    def end_round(self):
        if self.timer_event:
            self.timer_event.cancel()
            self.timer_event = None
        self.running = False
        s = self.state
        if s.round >= 3:
            t1, t2 = s.teams[1]["score"], s.teams[2]["score"]
            n1, n2 = s.teams[1]["name"], s.teams[2]["name"]
            winner = (f"{n1} победила!" if t1 > t2 else
                      f"{n2} победила!" if t2 > t1 else "Ничья!")
            self._send({"type": "game_over", "winner": winner,
                        "teams": self._teams_payload()})
            self.manager.current = "local_result"
        else:
            s.round += 1
            s.turn_index = 0
            s.reset_round_words()
            self._send({"type": "round_intro", "round": s.round,
                        "teams": self._teams_payload()})
            self.manager.current = "local_round_intro"


class LocalRoundIntro(Screen):
    def on_enter(self):
        self.clear_widgets()
        s = App.get_running_app().state
        layout = BoxLayout(orientation="vertical", padding=20, spacing=15)
        layout.add_widget(Label(text=f"Раунд {s.round}", font_size=30, bold=True))
        btn = Button(text="Начать раунд", size_hint=(1, None), height=60,
                     background_color=(0.3, 0.7, 0.4, 1))
        btn.bind(on_press=self.start_game)
        layout.add_widget(btn)
        self.add_widget(layout)

    def start_game(self, *a):
        app = App.get_running_app()
        if not isinstance(getattr(app, "transport", None), (LocalTransport, BluetoothTransport)):
            app.transport = LocalTransport(app)
        self.manager.current = "local_game"


class LocalResult(Screen):
    def on_enter(self):
        self.clear_widgets()
        s = App.get_running_app().state
        layout = BoxLayout(orientation="vertical", padding=20, spacing=10)
        t1, t2 = s.teams[1]["score"], s.teams[2]["score"]
        n1, n2 = s.teams[1]["name"], s.teams[2]["name"]
        win = f"{n1} победила!" if t1 > t2 else (f"{n2} победила!" if t2 > t1 else "Ничья!")
        layout.add_widget(Label(text="Игра завершена", font_size=28, bold=True))
        layout.add_widget(Label(text=f"{n1}: {t1} | {n2}: {t2}", font_size=22))
        layout.add_widget(Label(text=win, font_size=26, bold=True))
        btn = Button(text="Новая игра", size_hint=(1, None), height=60,
                     background_color=(0.3, 0.7, 0.4, 1))
        btn.bind(on_press=lambda *a: App.get_running_app().reset_to_mode())
        layout.add_widget(btn)
        self.add_widget(layout)


# ---------- BT-экраны ----------
class BTHostWaitScreen(Screen):
    def on_enter(self):
        self.clear_widgets()
        layout = BoxLayout(orientation="vertical", padding=20, spacing=12)
        layout.add_widget(Label(text="Bluetooth: ведущий", font_size=26, bold=True))
        layout.add_widget(Label(
            text="Сервер запущен. На телефонах игроков выберите\n"
                 "«Bluetooth (игрок)» и введите MAC ведущего.",
            font_size=14, halign="center"))
        self.mac_label = Label(text="", font_size=16, bold=True)
        layout.add_widget(self.mac_label)
        self.status = Label(text="Подключено: 0", font_size=16)
        layout.add_widget(self.status)
        self.btn_start = Button(text="Начать игру", size_hint=(1, None), height=60,
                                background_color=(0.3, 0.7, 0.4, 1))
        self.btn_start.bind(on_press=self.start_game)
        layout.add_widget(self.btn_start)
        self.add_widget(layout)
        self.update_status()
        self._ev = Clock.schedule_interval(self.refresh, 1)

    def on_leave(self):
        ev = getattr(self, "_ev", None)
        if ev:
            ev.cancel()
            self._ev = None

    def _host_mac(self):
        try:
            from jnius import autoclass
            adapter = autoclass("android.bluetooth.BluetoothAdapter").getDefaultAdapter()
            return f"MAC ведущего: {adapter.getAddress()}"
        except Exception:
            return ""

    def update_status(self):
        app = App.get_running_app()
        tr = getattr(app, "transport", None)
        n = len(getattr(tr, "clients", {}) or {}) if tr is not None else 0
        text = f"Подключено: {n}"
        names = [p["name"] for p in app.state.players]
        if names:
            text += " (" + ", ".join(names) + ")"
        self.status.text = text
        self.mac_label.text = self._host_mac()
        self.btn_start.disabled = len(app.state.players) < 2

    def set_players(self, players):
        self.update_status()

    def refresh(self, dt):
        self.update_status()
        return True

    def start_game(self, *a):
        app = App.get_running_app()
        s = app.state
        if len(s.players) < 2:
            app.show_toast("Нужно минимум 2 игрока")
            return
        s.round = 1
        s.turn_index = 0
        s.teams[1]["score"] = 0
        s.teams[2]["score"] = 0
        for p in s.players:
            p["score"] = 0
        s.reset_round_words()
        teams = {str(k): {"name": s.teams[k]["name"], "score": 0} for k in (1, 2)}
        app.transport.broadcast({"type": "game_start", "round": 1, "teams": teams})
        self.manager.current = "local_game"


class BTClientConnectScreen(Screen):
    def __init__(self, **kw):
        super().__init__(**kw)
        layout = BoxLayout(orientation="vertical", padding=20, spacing=12)
        layout.add_widget(Label(text="Bluetooth: игрок", font_size=26, bold=True))
        layout.add_widget(Label(
            text="Введите MAC-адрес ведущего\n(он показан на экране ведущего)",
            font_size=14, halign="center"))
        self.mac_input = TextInput(hint_text="AA:BB:CC:DD:EE:FF", multiline=False,
                                   size_hint=(1, None), height=55)
        layout.add_widget(self.mac_input)
        self.btn = Button(text="Подключиться", size_hint=(1, None), height=60,
                          background_color=(0.2, 0.6, 0.9, 1))
        self.btn.bind(on_press=self.connect)
        layout.add_widget(self.btn)
        self.status = Label(text="", font_size=14)
        layout.add_widget(self.status)
        self.add_widget(layout)

    def on_enter(self):
        self.set_connecting(False)

    def on_leave(self):
        self.set_connecting(False)

    def set_connecting(self, flag):
        self.btn.disabled = flag
        if flag:
            self.status.text = "Подключение..."
        else:
            self.status.text = ""

    def connect(self, *a):
        app = App.get_running_app()
        mac = self.mac_input.text.strip().upper().replace("-", ":")
        if len(mac) != 17 or mac.count(":") != 5:
            app.show_toast("Введите MAC вида AA:BB:CC:DD:EE:FF")
            return
        def _do():
            app.my_name = None
            old = getattr(app, "transport", None)
            if old is not None:
                try:
                    old.stop()
                except Exception:
                    pass
            app.transport = BluetoothTransport(app, role="client", mac=mac)
            app.transport.connect_client()
            self.set_connecting(True)
        request_bt_permissions(_do)


class BTClientRegisterScreen(Screen):
    def __init__(self, **kw):
        super().__init__(**kw)
        layout = BoxLayout(orientation="vertical", padding=12, spacing=6)
        layout.add_widget(Label(text="Ваше имя и 5 слов", font_size=22,
                                size_hint=(1, None), height=32))
        self.name_input = TextInput(hint_text="Имя", multiline=False,
                                    size_hint=(1, None), height=55)
        layout.add_widget(self.name_input)
        bottom = BoxLayout(orientation="vertical", spacing=8, size_hint=(1, 1))
        self.inputs = []
        for i in range(5):
            ti = TextInput(hint_text=f"Слово {i+1}", multiline=False,
                           font_size=22, size_hint=(1, 1))
            self.inputs.append(ti)
            bottom.add_widget(ti)
        btn = Button(text="Отправить", size_hint=(1, None), height=60,
                     background_color=(0.3, 0.7, 0.4, 1))
        btn.bind(on_press=self.register)
        bottom.add_widget(btn)
        layout.add_widget(bottom)
        self.add_widget(layout)

    def register(self, *a):
        app = App.get_running_app()
        name = self.name_input.text.strip()
        words = [ti.text.strip().lower() for ti in self.inputs if ti.text.strip()]
        if not name or len(words) < 5:
            app.show_toast("Введите имя и 5 слов")
            return
        tr = getattr(app, "transport", None)
        if not isinstance(tr, BluetoothTransport) or not tr.running:
            app.show_toast("Нет соединения с ведущим")
            return
        app.my_name = name
        tr.broadcast({"type": "register", "name": name, "words": words[:5]})
        self.manager.current = "bt_client_wait"


class BTClientWaitScreen(Screen):
    def on_enter(self):
        self.clear_widgets()
        layout = BoxLayout(orientation="vertical", padding=20, spacing=12)
        layout.add_widget(Label(text="Ожидание начала игры...", font_size=22))
        self.status = Label(text="", font_size=14)
        layout.add_widget(self.status)
        self.add_widget(layout)

    def on_net_message(self, msg):
        if msg.get("type") == "players":
            self.status.text = "Игроки: " + ", ".join(msg.get("players", []))


class ClientGameScreen(Screen):
    """Экран игрока по Bluetooth: только показывает состояние, присланное ведущим."""

    def __init__(self, **kw):
        super().__init__(**kw)
        layout = BoxLayout(orientation="vertical", padding=15, spacing=10)
        self.header = Label(text="Ожидание игры...", font_size=18)
        layout.add_widget(self.header)
        self.score_label = Label(text="", font_size=18)
        layout.add_widget(self.score_label)
        self.timer_label = Label(text="00:30", font_size=42, bold=True)
        layout.add_widget(self.timer_label)
        self.word_label = Label(text="—", font_size=36, bold=True)
        layout.add_widget(self.word_label)
        self.status = Label(text="", font_size=15)
        layout.add_widget(self.status)
        self.add_widget(layout)

    @staticmethod
    def _teams_text(teams):
        if not teams:
            return ""
        def g(k):
            return teams.get(str(k)) or teams.get(k) or {}
        a, b = g(1), g(2)
        return (f"{a.get('name', 'Команда A')} {a.get('score', 0)} : "
                f"{b.get('score', 0)} {b.get('name', 'Команда B')}")

    def apply_msg(self, msg):
        t = msg.get("type")
        app = App.get_running_app()
        if t == "game_start":
            self.header.text = f"Раунд {msg.get('round', 1)}"
            self.score_label.text = self._teams_text(msg.get("teams"))
            self.status.text = "Игра началась"
            self.timer_label.text = "00:30"
            self.word_label.text = "—"
        elif t == "turn":
            self.header.text = (f"Раунд {msg.get('round', 1)} | "
                                f"Ход: {msg.get('player', '')} ({msg.get('team', '')})")
            self.score_label.text = self._teams_text(msg.get("teams"))
            self.timer_label.text = f"00:{max(0, int(msg.get('time', 30))):02d}"
            if msg.get("player") == getattr(app, "my_name", None):
                self.word_label.text = "..."
                self.status.text = "Ваш ход: объясняйте слово команде"
            else:
                self.word_label.text = "(слово видно только тому, чей ход)"
                self.status.text = f"Ход: {msg.get('player', '')}"
        elif t == "word":
            self.word_label.text = msg.get("word") or "—"
        elif t == "timer":
            self.timer_label.text = f"00:{max(0, int(msg.get('time', 0))):02d}"
        elif t == "scores":
            self.score_label.text = self._teams_text(msg.get("teams"))
        elif t == "time_up":
            self.timer_label.text = "00:00"
            self.word_label.text = "—"
            self.status.text = "Время вышло!"
        elif t == "stopped":
            self.timer_label.text = f"00:{max(0, int(msg.get('time', 0))):02d}"
            self.status.text = "Пауза"
        elif t == "round_intro":
            self.header.text = f"Раунд {msg.get('round', 1)}"
            self.score_label.text = self._teams_text(msg.get("teams"))
            self.timer_label.text = "00:30"
            self.word_label.text = "—"
            self.status.text = "Раунд закончен. Ждём начала следующего..."
        elif t == "game_over":
            self.header.text = "Игра завершена"
            self.score_label.text = self._teams_text(msg.get("teams"))
            self.word_label.text = "—"
            self.status.text = msg.get("winner", "")


# ================== Приложение ==================
class WordsApp(App):
    def build(self):
        self.state = GameState()
        self.transport = None
        self.local_n = 2
        self.my_name = None

        sm = ScreenManager()
        sm.add_widget(ModeScreen(name="mode"))
        sm.add_widget(LocalSetupScreen(name="local_setup"))
        sm.add_widget(LocalPlayersScreen(name="local_players"))
        sm.add_widget(LocalTeamsScreen(name="local_teams"))
        sm.add_widget(LocalWordsScreen(name="local_words"))
        sm.add_widget(LocalGameIntroScreen(name="local_game_intro"))
        sm.add_widget(GameView(name="local_game"))
        sm.add_widget(LocalRoundIntro(name="local_round_intro"))
        sm.add_widget(LocalResult(name="local_result"))
        sm.add_widget(BTHostWaitScreen(name="bt_host_wait"))
        sm.add_widget(BTClientConnectScreen(name="bt_client_connect"))
        sm.add_widget(BTClientRegisterScreen(name="bt_client_register"))
        sm.add_widget(BTClientWaitScreen(name="bt_client_wait"))
        sm.add_widget(ClientGameScreen(name="bt_client_game"))
        self.sm = sm
        return sm

    # ---------- входящие сообщения ----------
    def on_net_message(self, msg):
        if not isinstance(msg, dict):
            return
        t = msg.get("type")
        tr = getattr(self, "transport", None)
        if isinstance(tr, BluetoothTransport) and tr.role == "host":
            if t == "register":
                self.handle_register(msg)
            return
        name = self.sm.current
        if name == "bt_client_wait":
            if t == "game_start":
                self.sm.current = "bt_client_game"
                self.sm.get_screen("bt_client_game").apply_msg(msg)
            else:
                self.sm.get_screen("bt_client_wait").on_net_message(msg)
        elif name == "bt_client_game":
            self.sm.get_screen("bt_client_game").apply_msg(msg)
        # локальный режим: экран обновляет себя сам, эхо рассылки игнорируем

    def handle_register(self, msg):
        name = (msg.get("name") or "").strip()
        words = [str(w).strip().lower() for w in (msg.get("words") or [])
                 if str(w).strip()]
        if not name or len(words) < 5:
            return
        s = self.state
        if any(p["name"] == name for p in s.players):
            return
        team = 1 if len(s.players) % 2 == 0 else 2
        s.players.append({"name": name, "team": team, "score": 0,
                          "words": words[:5]})
        tr = self.transport
        if tr is not None:
            tr.broadcast({"type": "players",
                          "players": [p["name"] for p in s.players],
                          "teams": {str(k): s.teams[k]["name"] for k in (1, 2)}})
        try:
            self.sm.get_screen("bt_host_wait").set_players(s.players)
        except Exception:
            pass

    # ---------- события Bluetooth ----------
    def on_bt_clients_changed(self):
        try:
            scr = self.sm.get_screen("bt_host_wait")
        except Exception:
            return
        if self.sm.current == "bt_host_wait":
            scr.update_status()

    def on_bt_connected(self):
        if self.sm.current == "bt_client_connect":
            self.sm.current = "bt_client_register"

    def on_bt_connect_failed(self):
        try:
            scr = self.sm.get_screen("bt_client_connect")
        except Exception:
            return
        if self.sm.current == "bt_client_connect":
            scr.set_connecting(False)

    def on_bt_disconnected(self):
        tr = getattr(self, "transport", None)
        if isinstance(tr, BluetoothTransport) and tr.role == "client":
            tr.running = False
            self.show_toast("Соединение с ведущим потеряно")
            if self.sm.current in ("bt_client_wait", "bt_client_game",
                                   "bt_client_register"):
                self.sm.current = "mode"

    def reset_to_mode(self):
        tr = getattr(self, "transport", None)
        if tr is not None:
            try:
                tr.stop()
            except Exception:
                pass
        self.transport = None
        self.state = GameState()
        self.my_name = None
        self.sm.current = "mode"

    def show_toast(self, message):
        from kivy.uix.popup import Popup
        popup = Popup(title="Внимание",
                      content=Label(text=message, font_size=16),
                      size_hint=(0.8, 0.3))
        popup.open()
        Clock.schedule_once(lambda *a: popup.dismiss(), 2)


if __name__ == "__main__":
    WordsApp().run()
