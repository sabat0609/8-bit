import tkinter as tk
import random
import sys

try:
    import RPi.GPIO as RGPIO
    _GPIO_OK = True
except Exception:
    _GPIO_OK = False
    RGPIO = None

GD_GPIO_PINS = {"JUMP": 20, "RESTART": 16, "EXIT": 6}  # BCM pins

class GeometryDashGame:
    WIDTH, HEIGHT = 480, 280
    SKY, GROUND = "#87CEEB", "#e4dccc"
    FPS = 60

    def __init__(self, parent, on_exit=None, kiosk=True):
        self.parent = parent
        self.on_exit = on_exit
        self.W, self.H = self.WIDTH, self.HEIGHT
        self.cv = tk.Canvas(parent, width=self.W, height=self.H, bg=self.SKY, highlightthickness=0)
        self.cv.pack()

        if kiosk:
            parent.overrideredirect(True)
            parent.attributes("-topmost", True)
        parent.geometry(f"{self.W}x{self.H}+0+0")

        # exact-size on high-DPI Windows (best-effort)
        if sys.platform.startswith("win"):
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                try:
                    ctypes.windll.user32.SetProcessDPIAware()
                except Exception:
                    pass
            parent.update_idletasks()
            aw, ah = parent.winfo_width(), parent.winfo_height()
            for _ in range(2):
                if abs(aw - self.W) <= 2 and abs(ah - self.H) <= 2: break
                rw = max(1, int(self.W * self.W / max(1, aw)))
                rh = max(1, int(self.H * self.H / max(1, ah)))
                parent.geometry(f"{rw}x{rh}+0+0")
                parent.update_idletasks()
                aw, ah = parent.winfo_width(), parent.winfo_height()

        # world metrics
        self.GROUND_H = 58
        self.GROUND_Y = self.H - self.GROUND_H
        self.SPEED_BASE = 3.2
        self.SPEED_SCALE = 0.004

        # player
        self.player_size = 22
        self.px = int(self.W * 0.25)
        self.py = self.GROUND_Y - self.player_size
        self.vy = 0.0
        self.GRAVITY = 0.8
        self.JUMP_VY = -12.5
        self.can_jump = True

        # draw statics
        self.cv.create_rectangle(0, self.GROUND_Y, self.W, self.H, fill=self.GROUND, outline="")
        self.cv.create_line(0, self.GROUND_Y, self.W, self.GROUND_Y, fill="#9c8", width=2)
        self.player_id = self.cv.create_rectangle(self.px, self.py, self.px+self.player_size,
                                                  self.py+self.player_size, fill="#ffcc33", outline="#cc9a1f", width=2)
        self.score = 0
        self.best  = 0
        self.t_score = self.cv.create_text(self.W//2, 26, text="0", font=("Consolas", 22, "bold"), fill="#ffffff")

        # obstacles
        self.spikes = []  # list of dicts: {"id": triangle_id, "x": float, "w": int, "h": int}
        self.spawn_cd = 0
        self.MIN_SPACING = 120
        self.SPAWN_OFFSET = 8

        # state
        self.running = True
        self.msg_id = None
        self._tick_ms = int(1000/self.FPS)

        # inputs
        self._bind_inputs()
        self._setup_gpio()

        # start now
        self._spawn_spike(initial=True)
        self._loop()
        parent.protocol("WM_DELETE_WINDOW", self._exit)

    # input binding
    def _bind_inputs(self):
        b = self.parent.bind_all
        for seq in ("<KeyPress-space>", "<KeyPress-Up>", "<KeyPress-w>", "<KeyPress-W>",
                    "<KeyPress-Return>", "<Button-1>"):
            b(seq, self._jump)
        for seq in ("<KeyPress-r>", "<KeyPress-R>"):
            b(seq, lambda e: self._restart())
        for seq in ("<KeyPress-Escape>",):
            b(seq, lambda e: self._exit())

    def _setup_gpio(self):
        if not _GPIO_OK: return
        RGPIO.setmode(RGPIO.BCM); RGPIO.setwarnings(False)
        for pin in GD_GPIO_PINS.values():
            RGPIO.setup(pin, RGPIO.IN, pull_up_down=RGPIO.PUD_UP)
        def schedule(fn): self.parent.after(0, fn)
        RGPIO.add_event_detect(GD_GPIO_PINS["JUMP"],    RGPIO.FALLING, callback=lambda c: schedule(lambda: self._jump(None)), bouncetime=60)
        RGPIO.add_event_detect(GD_GPIO_PINS["RESTART"], RGPIO.FALLING, callback=lambda c: schedule(self._restart),            bouncetime=180)
        RGPIO.add_event_detect(GD_GPIO_PINS["EXIT"],    RGPIO.FALLING, callback=lambda c: schedule(self._exit),               bouncetime=220)

    # main loop
    def _loop(self):
        if not self.running: return

        # physics
        self.vy = min(self.vy + self.GRAVITY, 16.0)
        self.py += self.vy
        if self.py + self.player_size >= self.GROUND_Y:
            self.py = self.GROUND_Y - self.player_size
            self.vy = 0.0
            self.can_jump = True
        self.cv.coords(self.player_id, self.px, self.py, self.px+self.player_size, self.py+self.player_size)

        # move spikes
        speed = self.SPEED_BASE + self.score * self.SPEED_SCALE
        remove_list = []
        for s in self.spikes:
            s["x"] -= speed
            self._position_spike(s)
            if s["x"] + s["w"] < -6:
                remove_list.append(s)
            if self._collide_spike(s):
                self._game_over()
                return
            if not s.get("scored") and s["x"] + s["w"] < self.px:
                s["scored"] = True
                self.score += 1
                self.best = max(self.best, self.score)
                self.cv.itemconfigure(self.t_score, text=str(self.score))
        for s in remove_list:
            self.cv.delete(s["id"]); self.spikes.remove(s)

        # spawn cadence
        if self.spawn_cd > 0:
            self.spawn_cd -= self._tick_ms
        if self._can_spawn():
            self._spawn_spike()
            self.spawn_cd = random.randint(700, 1000)

        self.parent.after(self._tick_ms, self._loop)

    # jump
    def _jump(self, _):
        if not self.running: return
        if self.can_jump:
            self.vy = self.JUMP_VY
            self.can_jump = False

    # spikes
    def _can_spawn(self):
        if self.spawn_cd > 0: return False
        if not self.spikes: return True
        return (self.W + self.SPAWN_OFFSET - self.spikes[-1]["x"]) >= self.MIN_SPACING

    def _spawn_spike(self, initial=False):
        base = random.choice([20, 24, 28])
        height = base
        x = self.W + (12 if initial else self.SPAWN_OFFSET)
        y = self.GROUND_Y
        tri = self.cv.create_polygon(
            x, y,
            x+base, y,
            x+base/2, y-height,
            fill="#57c057", outline="#3a8f3a", width=2
        )
        self.spikes.append({"id": tri, "x": x, "w": base, "h": height})
        # optional small multi-spike group
        if random.random() < 0.35 and not initial:
            for i in range(random.randint(1, 2)):
                dx = base + 18*(i+1)
                tri2 = self.cv.create_polygon(
                    x+dx, y, x+dx+base, y, x+dx+base/2, y-height,
                    fill="#57c057", outline="#3a8f3a", width=2
                )
                self.spikes.append({"id": tri2, "x": x+dx, "w": base, "h": height})

    def _position_spike(self, s):
        x = s["x"]; b = s["w"]; h = s["h"]; y = self.GROUND_Y
        self.cv.coords(s["id"], x, y, x+b, y, x+b/2, y-h)

    # collision
    def _collide_spike(self, s):
        # coarse AABB then triangle test
        px1, py1, px2, py2 = self.cv.coords(self.player_id)
        sx = s["x"]; b = s["w"]; h = s["h"]; gy = self.GROUND_Y
        sx1, sy1, sx2, sy2 = sx, gy-h, sx+b, gy
        # AABB reject
        if px2 < sx1 or px1 > sx2 or py2 < sy1 or py1 > sy2:
            return False
        # triangle: left edge (upwards) and right edge (upwards)
        cx, cy = sx + b/2, gy - h
        # Check if any player corner is inside the triangle
        for (x, y) in ((px1, py1), (px1, py2), (px2, py1), (px2, py2)):
            if self._point_in_triangle((x, y), (sx, gy), (sx+b, gy), (cx, cy)):
                return True
        # or triangle peak inside player box
        if px1 <= cx <= px2 and py1 <= cy <= py2:
            return True
        return False

    @staticmethod
    def _sign(p1, p2, p3):
        return (p1[0]-p3[0])*(p2[1]-p3[1]) - (p2[0]-p3[0])*(p1[1]-p3[1])

    @classmethod
    def _point_in_triangle(cls, pt, v1, v2, v3):
        b1 = cls._sign(pt, v1, v2) < 0.0
        b2 = cls._sign(pt, v2, v3) < 0.0
        b3 = cls._sign(pt, v3, v1) < 0.0
        return ((b1 == b2) and (b2 == b3))

    # states
    def _game_over(self):
        self.running = False
        self.msg_id = self.cv.create_text(
            self.W//2, self.H//2 - 8,
            text="GAME OVER, Try Again?",
            font=("Consolas", 18, "bold"),
            fill="#222"
        )

    def _restart(self):
        if self.msg_id: self.cv.delete(self.msg_id); self.msg_id = None
        for s in self.spikes:
            self.cv.delete(s["id"])
        self.spikes.clear()
        self.spawn_cd = 0
        self.score = 0
        self.cv.itemconfigure(self.t_score, text="0")
        self.py = self.GROUND_Y - self.player_size
        self.vy = 0.0
        self.can_jump = True
        self.running = True
        self._spawn_spike(initial=True)
        self.parent.after(self._tick_ms, self._loop)

    def _exit(self):
        if _GPIO_OK:
            try: RGPIO.cleanup()
            except Exception: pass
        try: self.parent.destroy()
        except Exception: pass
        if callable(self.on_exit): self.on_exit()


def launch_geometry_dash(self):
    import tkinter as tk
    def open_game():
        win = tk.Toplevel(self.root)
        win.geometry("480x280+0+0")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.focus_force()

        def back_to_menu():
            try: win.destroy()
            finally: self.root.focus_force()

        GeometryDashGame(win, on_exit=back_to_menu, kiosk=True)

    self.root.after(0, open_game)
