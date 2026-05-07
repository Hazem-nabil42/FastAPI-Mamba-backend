import sys
import math
import random
import pathlib
import pickle
import torch
import torch.nn as nn
import torch.nn.functional as F
import tkinter as tk
from tkinter import filedialog, messagebox
from PIL import Image, ImageTk

try:
    from mambapy.mamba import Mamba, MambaConfig
    MAMBA_AVAILABLE = True
except ImportError:
    MAMBA_AVAILABLE = False

try:
    from mario_gpt.utils import convert_level_to_png
    MARIOGPT_AVAILABLE = True
except ImportError:
    MARIOGPT_AVAILABLE = False


# ── Constants ──────────────────────────────────────────────────────────────────
GRID_ROWS   = 16
GRID_COLS   = 200
CELL_SIZE   = 22
PATCH_SIZE  = 16
NUM_PATCHES = math.ceil(GRID_COLS / PATCH_SIZE)
PATH_TILE   = "x"
AIR_TILE    = "-"

TILE_COLOR_MAP = {
    "-": "#12121f", "X": "#4a3728", "S": "#8b6914",
    "?": "#f5c518", "Q": "#e8a000", "E": "#c0392b",
    "<": "#27ae60", ">": "#27ae60", "[": "#1e8449",
    "]": "#1e8449", "o": "#f39c12", "x": "#00d4ff",
}
DEFAULT_COLOR    = "#555566"
PATH_COLOR       = "#00d4ff"
AIR_COLOR        = "#12121f"
GRID_LINE        = "#1e1e35"
PATCH_SEL_COLOR  = "#ff5555"
PATCH_IDLE_COLOR = "#1e1e35"

# Colors for each model slot
MODEL_A_COLOR = "#00d4ff"   # cyan
MODEL_B_COLOR = "#bd93f9"   # purple

# ── Difficulty colours for the seed dialog preview ────────────────────────────
DIFF_COLORS = [
    "#1a6b2a",  # 0 – easy green
    "#1a6b2a",
    "#2a7a1a",
    "#6b8b1a",
    "#8b7b1a",
    "#8b5a1a",
    "#8b3a1a",
    "#8b1a1a",
    "#7a0a0a",
    "#6a0000",  # 9 – brutal red
]


# ── Seeded Path Generator (Continuous Wave) ────────────────────────────────────
def generate_seeded_path(difficulty: int, seed: int,
                          rows: int = GRID_ROWS,
                          cols: int = GRID_COLS) -> list:
    """
    Returns a rows×cols grid of booleans (True = path cell).
    
    The path is ALWAYS connected (no gaps).
    It is generated as a continuous mathematical wave.
    Difficulty directly controls the Amplitude and Wavelength.
    Mario physics constraints (max 3 tiles vertical jump per step) are strictly enforced.
    """
    rng = random.Random(seed * 1234567 + difficulty * 777 + 1)
    grid = [[False] * cols for _ in range(rows)]
    
    # Map difficulty (0 to 9) to a 0.0 - 1.0 scale
    d = difficulty / 9.0
    
    # Base Y position (lower on screen for easy, centered for hard)
    # rows = 16. Safe Y range is ~3 to 13.
    base_y = 8 + int((1.0 - d) * 3)
    
    # Amplitude: how high/low the wave goes from base_y
    # diff 0 -> amp 0 (flat)
    # diff 9 -> amp 5 (sweeps from Y=3 to Y=13)
    amplitude = d * 5.0
    
    # Wave length: horizontal stretching of the wave
    # diff 0 -> long, smooth (length 30)
    # diff 9 -> more varied (length 8)
    wave_length = 30.0 - (d * 22.0)
    
    # Randomize phase shifts for seed variance
    phase1 = rng.random() * math.pi * 2
    phase2 = rng.random() * math.pi * 2
    
    prev_y = base_y
    
    for c in range(cols):
        if amplitude == 0:
            target_y = base_y
        else:
            # Composite sine wave for a natural organic look
            w1 = math.sin(c / wave_length + phase1)
            w2 = 0.5 * math.sin(c / (wave_length * 0.5) + phase2)
            combined = (w1 + w2) / 1.5  # normalize roughly to [-1, 1]
            
            target_y = round(base_y + combined * amplitude)
        
        # Absolute limits within the grid
        target_y = max(3, min(13, target_y))
        
        # Enforce physical constraints (max 3 tiles vertical jump per column)
        # dy is change in Y (negative is UP in screen coordinates)
        dy = target_y - prev_y
        
        max_up = 2    # Mario can comfortably jump 2 blocks; 3 is the extreme limit
        max_down = 2  # Keep falls safe for continuous platforms
        
        if dy < -max_up:
            dy = -max_up
        elif dy > max_down:
            dy = max_down
            
        actual_y = prev_y + dy
        actual_y = max(3, min(13, actual_y))
        
        # Paint 3 tiles thick for solid connectivity and fewer gaps
        grid[actual_y][c] = True
        grid[actual_y + 1][c] = True
        grid[actual_y + 2][c] = True
        
        prev_y = actual_y
        
    return grid


# ── Seed Dialog ────────────────────────────────────────────────────────────────
class SeedDialog(tk.Toplevel):
    """
    Modal dialog for entering difficulty (0-9) and RNG seed.
    Shows a live minimap preview of the path as the user adjusts sliders.
    """

    MINI_CELL = 4
    MINI_W    = GRID_COLS  * 4
    MINI_H    = GRID_ROWS  * 4

    def __init__(self, parent):
        super().__init__(parent)
        self.title("Auto-Draw Seeded Path")
        self.configure(bg="#0b0b18")
        self.resizable(False, False)
        self.grab_set()          # modal

        self.result_grid = None  # filled on OK
        self.difficulty  = tk.IntVar(value=3)
        self.seed        = tk.IntVar(value=42)

        self._build()
        self._preview()

        # Centre over parent
        self.update_idletasks()
        px = parent.winfo_rootx() + (parent.winfo_width()  - self.winfo_width())  // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{px}+{py}")

    def _build(self):
        BG  = "#0b0b18"
        FG  = "#9999cc"
        FG2 = "#555577"
        FONT_N = ("Courier", 9)

        pad = dict(padx=18, pady=6)

        tk.Label(self, text="SEEDED PATH GENERATOR",
                 bg=BG, fg="#00d4ff", font=("Courier", 12, "bold"),
                 pady=14).pack(fill=tk.X)

        # ── Difficulty ────────────────────────────────────────────────────────
        diff_frame = tk.Frame(self, bg=BG)
        diff_frame.pack(fill=tk.X, **pad)

        tk.Label(diff_frame, text="Difficulty  (0 = easy  ·  9 = brutal)",
                 bg=BG, fg=FG2, font=FONT_N).pack(anchor=tk.W)

        row = tk.Frame(diff_frame, bg=BG)
        row.pack(fill=tk.X, pady=(4, 0))

        self.diff_scale = tk.Scale(
            row, variable=self.difficulty,
            from_=0, to=9, orient=tk.HORIZONTAL, length=320,
            command=self._on_diff_change,
            bg=BG, fg=FG, troughcolor="#1e1e35",
            highlightthickness=0, showvalue=False, resolution=1,
        )
        self.diff_scale.pack(side=tk.LEFT)

        self.diff_badge = tk.Label(row, text="3",
                                   bg=DIFF_COLORS[3], fg="#ffffff",
                                   font=("Courier", 16, "bold"),
                                   width=3, anchor=tk.CENTER)
        self.diff_badge.pack(side=tk.LEFT, padx=(10, 0))

        self.diff_desc = tk.Label(diff_frame, text=self._diff_label(3),
                                  bg=BG, fg=FG2, font=FONT_N, anchor=tk.W)
        self.diff_desc.pack(anchor=tk.W, pady=(2, 0))

        # ── Seed ──────────────────────────────────────────────────────────────
        seed_frame = tk.Frame(self, bg=BG)
        seed_frame.pack(fill=tk.X, **pad)

        tk.Label(seed_frame, text="RNG seed  (any integer)",
                 bg=BG, fg=FG2, font=FONT_N).pack(anchor=tk.W)

        seed_row = tk.Frame(seed_frame, bg=BG)
        seed_row.pack(fill=tk.X, pady=(4, 0))

        self.seed_entry = tk.Entry(
            seed_row, textvariable=self.seed,
            width=10, bg="#1e1e35", fg="#00d4ff",
            insertbackground="#00d4ff",
            relief=tk.FLAT, font=("Courier", 13, "bold"),
            justify=tk.CENTER,
        )
        self.seed_entry.pack(side=tk.LEFT, ipady=5)
        self.seed_entry.bind("<Return>",   lambda _: self._preview())
        self.seed_entry.bind("<FocusOut>", lambda _: self._preview())

        tk.Button(seed_row, text="⚄  Random seed",
                  command=self._random_seed,
                  bg="#1e1e35", fg=FG2,
                  relief=tk.FLAT, padx=10, pady=5,
                  font=FONT_N, cursor="hand2",
                  activeforeground="#ffffff", activebackground="#2a2a5a",
                  ).pack(side=tk.LEFT, padx=(10, 0))

        # ── Mini preview canvas ────────────────────────────────────────────────
        tk.Label(self, text="PREVIEW",
                 bg=BG, fg=FG2, font=FONT_N, anchor=tk.W,
                 padx=18).pack(anchor=tk.W)

        self.mini = tk.Canvas(
            self, width=self.MINI_W, height=self.MINI_H,
            bg=AIR_COLOR, highlightthickness=1,
            highlightbackground="#1e1e35",
        )
        self.mini.pack(padx=18, pady=(2, 10))

        self.stats_var = tk.StringVar(value="")
        tk.Label(self, textvariable=self.stats_var,
                 bg=BG, fg=FG2, font=FONT_N, anchor=tk.W,
                 padx=18).pack(anchor=tk.W, pady=(0, 6))

        # ── Buttons ───────────────────────────────────────────────────────────
        btn_row = tk.Frame(self, bg=BG)
        btn_row.pack(fill=tk.X, padx=18, pady=(4, 16))

        tk.Button(btn_row, text="✕  Cancel",
                  command=self.destroy,
                  bg="#1e1e35", fg=FG2,
                  relief=tk.FLAT, padx=14, pady=8,
                  font=FONT_N, cursor="hand2",
                  activeforeground="#ffffff", activebackground="#2a2a5a",
                  ).pack(side=tk.LEFT)

        tk.Button(btn_row, text="✓  Apply path",
                  command=self._apply,
                  bg="#0e4a28", fg="#00ff88",
                  relief=tk.FLAT, padx=14, pady=8,
                  font=("Courier", 11, "bold"), cursor="hand2",
                  activeforeground="#ffffff", activebackground="#166638",
                  ).pack(side=tk.RIGHT)

    @staticmethod
    def _diff_label(d):
        labels = [
            "0 — perfectly flat connected path",
            "1 — very gentle long ripples",
            "2 — smooth, sweeping waves",
            "3 — noticeable rolling hills",
            "4 — moderate amplitude, shorter waves",
            "5 — pronounced hills and valleys",
            "6 — steep waves, frequent up/down",
            "7 — aggressive continuous terrain",
            "8 — sharp, high-amplitude spikes",
            "9 — maximum chaos, continuous 3-tile staircases",
        ]
        return labels[d]

    def _on_diff_change(self, _=None):
        d = self.difficulty.get()
        self.diff_badge.config(text=str(d), bg=DIFF_COLORS[d])
        self.diff_desc.config(text=self._diff_label(d))
        self._preview()

    def _random_seed(self):
        self.seed.set(random.randint(0, 99999))
        self._preview()

    def _preview(self):
        try:
            d = self.difficulty.get()
            s = self.seed.get()
        except tk.TclError:
            return

        grid = generate_seeded_path(d, s)
        self._draw_mini(grid)

        cells = sum(grid[r][c] for r in range(GRID_ROWS) for c in range(GRID_COLS))
        col_heights = []
        for c in range(GRID_COLS):
            for r in range(GRID_ROWS):
                if grid[r][c]:
                    col_heights.append(r)
                    break
        span = (max(col_heights) - min(col_heights)) if col_heights else 0

        self.stats_var.set(
            f"cells: {cells}   vertical span: {span} rows   "
            f"difficulty: {d}/9   seed: {s}"
        )
        self.result_grid = grid

    def _draw_mini(self, grid):
        mc = self.MINI_CELL
        self.mini.delete("all")
        self.mini.config(bg=AIR_COLOR)

        for r in range(GRID_ROWS):
            for c in range(GRID_COLS):
                if grid[r][c]:
                    x0 = c * mc
                    y0 = r * mc
                    self.mini.create_rectangle(
                        x0, y0, x0 + mc, y0 + mc,
                        fill=PATH_COLOR, outline="",
                    )

        for p in range(1, NUM_PATCHES):
            x = p * PATCH_SIZE * mc
            self.mini.create_line(x, 0, x, GRID_ROWS * mc,
                                  fill="#334466", width=1)

    def _apply(self):
        self._preview()
        self.destroy()


# ── Shared blocks ──────────────────────────────────────────────────────────────
class SinusoidalTimestepEmbedding(nn.Module):
    def __init__(self, embedding_dim):
        super().__init__()
        self.embedding_dim = embedding_dim
        self.projection = nn.Sequential(
            nn.Linear(embedding_dim, embedding_dim * 2), nn.SiLU(),
            nn.Linear(embedding_dim * 2, embedding_dim),
        )

    def forward(self, timesteps):
        half_dim = self.embedding_dim // 2
        freqs = torch.exp(
            -torch.arange(half_dim, device=timesteps.device).float() *
            (torch.log(torch.tensor(10000.0)) / (half_dim - 1))
        )
        angles  = timesteps.float().unsqueeze(1) * freqs.unsqueeze(0)
        raw_emb = torch.cat([angles.sin(), angles.cos()], dim=-1)
        return self.projection(raw_emb)


class ResidualBlock(nn.Module):
    def __init__(self, in_channels, out_channels, time_dim):
        super().__init__()
        self.time_projection = nn.Sequential(nn.SiLU(), nn.Linear(time_dim, out_channels))
        self.block1 = nn.Sequential(
            nn.GroupNorm(min(8, in_channels), in_channels), nn.SiLU(),
            nn.Conv2d(in_channels, out_channels, kernel_size=3, padding=1),
        )
        self.block2 = nn.Sequential(
            nn.GroupNorm(min(8, out_channels), out_channels), nn.SiLU(),
            nn.Conv2d(out_channels, out_channels, kernel_size=3, padding=1),
        )
        self.residual_conv = (
            nn.Conv2d(in_channels, out_channels, kernel_size=1)
            if in_channels != out_channels else nn.Identity()
        )

    def forward(self, x, time_embedding):
        h = self.block1(x) + self.time_projection(time_embedding).unsqueeze(-1).unsqueeze(-1)
        return self.block2(h) + self.residual_conv(x)


# ── Legacy Mamba bottleneck (single-direction, matches old checkpoints) ────────
class MambaBottleneckBlockLegacy(nn.Module):
    def __init__(self, channels, d_state: int = 16):
        super().__init__()
        self.norm  = nn.GroupNorm(min(8, channels), channels)
        cfg        = MambaConfig(d_model=channels, n_layers=1, d_state=d_state)
        self.mamba = Mamba(cfg)

    def forward(self, x):
        B, C, H, W = x.shape
        h   = self.norm(x)
        seq = h.view(B, C, H * W).transpose(1, 2)
        out = self.mamba(seq)
        out = out.transpose(1, 2).view(B, C, H, W)
        return x + out


# ── Legacy Attention bottleneck ───────────────────────────────────────────────
class AttentionBottleneckBlockLegacy(nn.Module):
    def __init__(self, channels, num_heads: int = 4):
        super().__init__()
        self.norm      = nn.GroupNorm(min(8, channels), channels)
        self.attention = nn.MultiheadAttention(channels, num_heads, batch_first=True)

    def forward(self, x):
        B, C, H, W = x.shape
        h   = self.norm(x)
        seq = h.view(B, C, H * W).transpose(1, 2)
        out, _ = self.attention(seq, seq, seq)
        out = out.transpose(1, 2).view(B, C, H, W)
        return x + out


# ── Mamba bottleneck (4-direction bidirectional scan) ─────────────────────────
class MambaBottleneckBlock(nn.Module):
    def __init__(self, channels, d_state: int = 16):
        super().__init__()
        self.norm = nn.GroupNorm(min(8, channels), channels)
        cfg = MambaConfig(d_model=channels, n_layers=1, d_state=d_state)
        self.mamba_row_fwd = Mamba(cfg)
        self.mamba_row_bwd = Mamba(cfg)
        self.mamba_col_fwd = Mamba(cfg)
        self.mamba_col_bwd = Mamba(cfg)
        self.merge = nn.Linear(channels * 4, channels)

    def forward(self, x):
        B, C, H, W = x.shape
        h       = self.norm(x)
        seq_row = h.view(B, C, H * W).transpose(1, 2)
        out_rf  = self.mamba_row_fwd(seq_row)
        out_rb  = self.mamba_row_bwd(seq_row.flip(1)).flip(1)
        seq_col = h.permute(0, 1, 3, 2).contiguous().view(B, C, H * W).transpose(1, 2)
        out_cf  = self.mamba_col_fwd(seq_col)
        out_cb  = self.mamba_col_bwd(seq_col.flip(1)).flip(1)
        merged  = torch.cat([out_rf, out_rb, out_cf, out_cb], dim=-1)
        merged  = self.merge(merged).transpose(1, 2).view(B, C, H, W)
        return x + merged


# ── Attention bottleneck ───────────────────────────────────────────────────────
class AttentionBottleneckBlock(nn.Module):
    def __init__(self, channels, num_heads: int = 4):
        super().__init__()
        self.norm  = nn.GroupNorm(min(8, channels), channels)
        self.attn  = nn.MultiheadAttention(channels, num_heads, batch_first=True)
        self.proj  = nn.Linear(channels, channels)

    def forward(self, x):
        B, C, H, W = x.shape
        h   = self.norm(x)
        seq = h.view(B, C, H * W).transpose(1, 2)
        out, _ = self.attn(seq, seq, seq)
        out = self.proj(out)
        out = out.transpose(1, 2).view(B, C, H, W)
        return x + out


# ── UNet — Legacy Mamba variant ───────────────────────────────────────────────
class UNetDenoiserMambaLegacy(nn.Module):
    def __init__(self, in_channels, base_channels, time_dim):
        super().__init__()
        ch = base_channels
        self.timestep_embedder = SinusoidalTimestepEmbedding(time_dim)
        self.input_conv        = nn.Conv2d(in_channels, ch, kernel_size=3, padding=1)
        self.down1             = ResidualBlock(ch,     ch * 2, time_dim)
        self.down2             = ResidualBlock(ch * 2, ch * 4, time_dim)
        self.pool              = nn.MaxPool2d(2)
        self.bottleneck1       = ResidualBlock(ch * 4, ch * 4, time_dim)
        self.bottleneck_block  = MambaBottleneckBlockLegacy(ch * 4, d_state=16)
        self.bottleneck2       = ResidualBlock(ch * 4, ch * 4, time_dim)
        self.upsample          = nn.Upsample(scale_factor=2, mode="nearest")
        self.up2               = ResidualBlock(ch * 4 + ch * 4, ch * 2, time_dim)
        self.up1               = ResidualBlock(ch * 2 + ch * 2, ch,     time_dim)
        self.output_conv       = nn.Sequential(
            nn.GroupNorm(min(8, ch), ch), nn.SiLU(),
            nn.Conv2d(ch, in_channels, kernel_size=1),
        )

    def forward(self, noisy_patch, timesteps):
        time_emb = self.timestep_embedder(timesteps)
        x   = self.input_conv(noisy_patch)
        d1  = self.down1(x,   time_emb);  d1p = self.pool(d1)
        d2  = self.down2(d1p, time_emb);  d2p = self.pool(d2)
        b   = self.bottleneck1(d2p, time_emb)
        b   = self.bottleneck_block(b)
        b   = self.bottleneck2(b, time_emb)
        u2  = self.up2(torch.cat([self.upsample(b),  d2], dim=1), time_emb)
        u1  = self.up1(torch.cat([self.upsample(u2), d1], dim=1), time_emb)
        return self.output_conv(u1)


# ── UNet — Legacy Attention variant ──────────────────────────────────────────
class UNetDenoiserAttentionLegacy(nn.Module):
    def __init__(self, in_channels, base_channels, time_dim):
        super().__init__()
        ch = base_channels
        self.timestep_embedder = SinusoidalTimestepEmbedding(time_dim)
        self.input_conv        = nn.Conv2d(in_channels, ch, kernel_size=3, padding=1)
        self.down1             = ResidualBlock(ch,     ch * 2, time_dim)
        self.down2             = ResidualBlock(ch * 2, ch * 4, time_dim)
        self.pool              = nn.MaxPool2d(2)
        self.bottleneck1       = ResidualBlock(ch * 4, ch * 4, time_dim)
        self.bottleneck_block  = AttentionBottleneckBlockLegacy(ch * 4, num_heads=4)
        self.bottleneck2       = ResidualBlock(ch * 4, ch * 4, time_dim)
        self.upsample          = nn.Upsample(scale_factor=2, mode="nearest")
        self.up2               = ResidualBlock(ch * 4 + ch * 4, ch * 2, time_dim)
        self.up1               = ResidualBlock(ch * 2 + ch * 2, ch,     time_dim)
        self.output_conv       = nn.Sequential(
            nn.GroupNorm(min(8, ch), ch), nn.SiLU(),
            nn.Conv2d(ch, in_channels, kernel_size=1),
        )

    def forward(self, noisy_patch, timesteps):
        time_emb = self.timestep_embedder(timesteps)
        x   = self.input_conv(noisy_patch)
        d1  = self.down1(x,   time_emb);  d1p = self.pool(d1)
        d2  = self.down2(d1p, time_emb);  d2p = self.pool(d2)
        b   = self.bottleneck1(d2p, time_emb)
        b   = self.bottleneck_block(b)
        b   = self.bottleneck2(b, time_emb)
        u2  = self.up2(torch.cat([self.upsample(b),  d2], dim=1), time_emb)
        u1  = self.up1(torch.cat([self.upsample(u2), d1], dim=1), time_emb)
        return self.output_conv(u1)


# ── UNet — Mamba variant ───────────────────────────────────────────────────────
class UNetDenoiserMamba(nn.Module):
    def __init__(self, in_channels, base_channels, time_dim):
        super().__init__()
        ch = base_channels
        self.timestep_embedder = SinusoidalTimestepEmbedding(time_dim)
        self.input_conv        = nn.Conv2d(in_channels, ch, kernel_size=3, padding=1)
        self.down1             = ResidualBlock(ch,     ch * 2, time_dim)
        self.down2             = ResidualBlock(ch * 2, ch * 4, time_dim)
        self.pool              = nn.MaxPool2d(2)
        self.bottleneck1       = ResidualBlock(ch * 4, ch * 4, time_dim)
        self.bottleneck_mamba  = MambaBottleneckBlock(ch * 4, d_state=16)
        self.bottleneck2       = ResidualBlock(ch * 4, ch * 4, time_dim)
        self.upsample          = nn.Upsample(scale_factor=2, mode="nearest")
        self.up2               = ResidualBlock(ch * 4 + ch * 4, ch * 2, time_dim)
        self.up1               = ResidualBlock(ch * 2 + ch * 2, ch,     time_dim)
        self.output_conv       = nn.Sequential(
            nn.GroupNorm(min(8, ch), ch), nn.SiLU(),
            nn.Conv2d(ch, in_channels, kernel_size=1),
        )

    def forward(self, noisy_patch, timesteps):
        time_emb = self.timestep_embedder(timesteps)
        x   = self.input_conv(noisy_patch)
        d1  = self.down1(x,   time_emb);  d1p = self.pool(d1)
        d2  = self.down2(d1p, time_emb);  d2p = self.pool(d2)
        b   = self.bottleneck1(d2p, time_emb)
        b   = self.bottleneck_mamba(b)
        b   = self.bottleneck2(b, time_emb)
        u2  = self.up2(torch.cat([self.upsample(b),  d2], dim=1), time_emb)
        u1  = self.up1(torch.cat([self.upsample(u2), d1], dim=1), time_emb)
        return self.output_conv(u1)


# ── UNet — Attention variant ───────────────────────────────────────────────────
class UNetDenoiserAttention(nn.Module):
    def __init__(self, in_channels, base_channels, time_dim):
        super().__init__()
        ch = base_channels
        self.timestep_embedder  = SinusoidalTimestepEmbedding(time_dim)
        self.input_conv         = nn.Conv2d(in_channels, ch, kernel_size=3, padding=1)
        self.down1              = ResidualBlock(ch,     ch * 2, time_dim)
        self.down2              = ResidualBlock(ch * 2, ch * 4, time_dim)
        self.pool               = nn.MaxPool2d(2)
        self.bottleneck1        = ResidualBlock(ch * 4, ch * 4, time_dim)
        self.bottleneck_attn    = AttentionBottleneckBlock(ch * 4, num_heads=4)
        self.bottleneck2        = ResidualBlock(ch * 4, ch * 4, time_dim)
        self.upsample           = nn.Upsample(scale_factor=2, mode="nearest")
        self.up2                = ResidualBlock(ch * 4 + ch * 4, ch * 2, time_dim)
        self.up1                = ResidualBlock(ch * 2 + ch * 2, ch,     time_dim)
        self.output_conv        = nn.Sequential(
            nn.GroupNorm(min(8, ch), ch), nn.SiLU(),
            nn.Conv2d(ch, in_channels, kernel_size=1),
        )

    def forward(self, noisy_patch, timesteps):
        time_emb = self.timestep_embedder(timesteps)
        x   = self.input_conv(noisy_patch)
        d1  = self.down1(x,   time_emb);  d1p = self.pool(d1)
        d2  = self.down2(d1p, time_emb);  d2p = self.pool(d2)
        b   = self.bottleneck1(d2p, time_emb)
        b   = self.bottleneck_attn(b)
        b   = self.bottleneck2(b, time_emb)
        u2  = self.up2(torch.cat([self.upsample(b),  d2], dim=1), time_emb)
        u1  = self.up1(torch.cat([self.upsample(u2), d1], dim=1), time_emb)
        return self.output_conv(u1)


# ── Auto-detect architecture from checkpoint state dict keys ───────────────────
def detect_arch_from_checkpoint(state_dict_keys):
    for key in state_dict_keys:
        if "bottleneck_block.mamba"     in key:  return "mamba_legacy"
        if "bottleneck_block.attention" in key:  return "attention_legacy"
        if "bottleneck_mamba"           in key:  return "mamba"
        if "bottleneck_attn"            in key:  return "attention"
    return "mamba_legacy"


def build_model_from_checkpoint(ckpt):
    arch = detect_arch_from_checkpoint(ckpt["model_state_dict"].keys())
    CLASS_MAP = {
        "mamba_legacy":     UNetDenoiserMambaLegacy,
        "attention_legacy": UNetDenoiserAttentionLegacy,
        "mamba":            UNetDenoiserMamba,
        "attention":        UNetDenoiserAttention,
    }
    model = CLASS_MAP[arch](
        in_channels   = ckpt["num_tile_types"],
        base_channels = ckpt["base_channels"],
        time_dim      = ckpt["time_dim"],
    )
    model.load_state_dict(ckpt["model_state_dict"])
    model.eval()
    return model, arch.replace("_", "-")


def load_checkpoint(path):
    path = pathlib.Path(path)
    if path.is_dir():
        root_dir = path
        if not (root_dir / "data.pkl").exists():
            subdirs = [d for d in root_dir.iterdir() if d.is_dir()]
            if len(subdirs) == 1 and (subdirs[0] / "data.pkl").exists():
                root_dir = subdirs[0]
            else:
                raise ValueError(
                    "Directory checkpoint must contain data.pkl or a single subdirectory with data.pkl"
                )

        data_path = root_dir / "data.pkl"
        with open(data_path, "rb") as f:
            class CheckpointUnpickler(pickle.Unpickler):
                def persistent_load(self, saved_id):
                    if saved_id[0] != "storage":
                        raise RuntimeError(f"Unexpected persistent id: {saved_id}")
                    storage_type, key, location, numel = saved_id[1:]
                    storage_file = root_dir / "data" / key
                    return storage_type.from_file(str(storage_file), False, numel)

            return CheckpointUnpickler(f).load()

    return torch.load(str(path), map_location=DEVICE, weights_only=False)


# ── Diffusion helpers ──────────────────────────────────────────────────────────
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")


def build_alpha_bar(num_steps):
    steps     = torch.arange(num_steps + 1, dtype=torch.float)
    alpha_bar = torch.cos(((steps / num_steps) + 0.008) / 1.008 * torch.pi * 0.5) ** 2
    alpha_bar = alpha_bar / alpha_bar[0]
    return alpha_bar[1:]


@torch.no_grad()
def run_generation(path_mask_2d, model, alpha_bar, tile_to_index,
                   num_tile_types, diffusion_steps,
                   enemy_bias=0.0, num_inference_steps=200):
    model.eval()
    path_mask_2d = path_mask_2d.to(DEVICE)
    enemy_idx    = tile_to_index.get("E", None)
    path_idx     = tile_to_index.get(PATH_TILE, 0)

    path_onehot = torch.zeros(1, num_tile_types, PATCH_SIZE, PATCH_SIZE, device=DEVICE)
    path_onehot[0, path_idx] = path_mask_2d

    noisy_x = torch.randn(1, num_tile_types, PATCH_SIZE, PATCH_SIZE, device=DEVICE)
    frozen  = path_mask_2d.unsqueeze(0).unsqueeze(0).expand_as(noisy_x)
    noisy_x = frozen * path_onehot + (1 - frozen) * noisy_x

    steps = torch.linspace(diffusion_steps - 1, 0, num_inference_steps).long().to(DEVICE)

    for timestep in steps:
        t_batch = timestep.unsqueeze(0)
        pred    = model(noisy_x, t_batch)

        if enemy_bias != 0.0 and enemy_idx is not None:
            pred[:, enemy_idx] += enemy_bias

        ab_prev = alpha_bar[timestep - 1] if timestep > 0 else torch.tensor(1.0, device=DEVICE)
        if timestep > 0:
            noise   = torch.randn_like(noisy_x)
            noisy_x = torch.sqrt(ab_prev) * pred + torch.sqrt(1 - ab_prev) * noise * 0.1
        else:
            noisy_x = pred
        noisy_x = frozen * path_onehot + (1 - frozen) * noisy_x

    tile_ids   = noisy_x[0].argmax(dim=0).cpu().numpy()
    path_flags = path_mask_2d.cpu().numpy()
    return tile_ids, path_flags


def decode_patch(tile_ids, path_flags, index_to_tile):
    return [
        [
            PATH_TILE if path_flags[r][c] == 1.0
            else index_to_tile.get(int(tile_ids[r][c]), AIR_TILE)
            for c in range(PATCH_SIZE)
        ]
        for r in range(PATCH_SIZE)
    ]


# ── Sprite viewer ──────────────────────────────────────────────────────────────
def open_sprite_viewer(parent, level_grid):
    level_as_strings = ["".join(row) for row in level_grid]
    result           = convert_level_to_png(level_as_strings)
    sprite_image     = result[0]

    viewer = tk.Toplevel(parent)
    viewer.title("Generated Level — Real Mario Tile Sprites")
    viewer.configure(bg="#0b0b18")

    img_width, img_height = sprite_image.size
    screen_width          = viewer.winfo_screenwidth()
    scale_factor          = max(1, min(4, screen_width // img_width))
    display_image         = sprite_image.resize(
        (img_width * scale_factor, img_height * scale_factor), Image.NEAREST
    )
    photo = ImageTk.PhotoImage(display_image)

    tk.Label(viewer, text="Real Mario Tile Sprites  (via mario-gpt)",
             bg="#0b0b18", fg="#9999cc", font=("Courier", 10, "bold"), pady=8
             ).pack(side=tk.TOP, fill=tk.X)

    canvas_frame = tk.Frame(viewer, bg="#0b0b18")
    canvas_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

    h_scroll = tk.Scrollbar(canvas_frame, orient=tk.HORIZONTAL,
                             bg="#111128", troughcolor="#0b0b18", activebackground="#2a2a50")
    h_scroll.pack(side=tk.BOTTOM, fill=tk.X)
    v_scroll = tk.Scrollbar(canvas_frame, orient=tk.VERTICAL,
                             bg="#111128", troughcolor="#0b0b18", activebackground="#2a2a50")
    v_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    canvas_w      = min(display_image.width,  screen_width - 60)
    canvas_h      = min(display_image.height, viewer.winfo_screenheight() - 160)
    sprite_canvas = tk.Canvas(
        canvas_frame, width=canvas_w, height=canvas_h,
        scrollregion=(0, 0, display_image.width, display_image.height),
        bg="#0b0b18", highlightthickness=0,
        xscrollcommand=h_scroll.set, yscrollcommand=v_scroll.set,
    )
    sprite_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    h_scroll.config(command=sprite_canvas.xview)
    v_scroll.config(command=sprite_canvas.yview)
    sprite_canvas.create_image(0, 0, anchor=tk.NW, image=photo)
    sprite_canvas.image = photo

    tk.Button(viewer, text="💾  Save Sprite Image",
              command=lambda: _save_sprite(sprite_image),
              bg="#1e1e40", fg="#9999cc", relief=tk.FLAT, padx=12, pady=6,
              font=("Courier", 10, "bold"), cursor="hand2",
              activeforeground="#ffffff", activebackground="#2a2a5a"
              ).pack(side=tk.BOTTOM, pady=(0, 10))


def _save_sprite(pil_image):
    save_path = filedialog.asksaveasfilename(
        title="Save sprite image", defaultextension=".png",
        filetypes=[("PNG image", "*.png"), ("All files", "*.*")]
    )
    if save_path:
        pil_image.save(save_path)
        messagebox.showinfo("Saved", f"Sprite image saved to:\n{save_path}")


# ── Model slot dataclass ───────────────────────────────────────────────────────
class ModelSlot:
    def __init__(self):
        self.model           = None
        self.alpha_bar       = None
        self.tile_to_index   = None
        self.index_to_tile   = None
        self.num_tile_types  = None
        self.diffusion_steps = None
        self.arch            = None
        self.filename        = None

    @property
    def is_loaded(self):
        return self.model is not None

    def load(self, path):
        ckpt = load_checkpoint(path)
        self.tile_to_index   = ckpt["tile_to_index"]
        self.index_to_tile   = ckpt["index_to_tile"]
        self.num_tile_types  = ckpt["num_tile_types"]
        self.diffusion_steps = ckpt["diffusion_steps"]
        self.model, self.arch = build_model_from_checkpoint(ckpt)
        self.model.to(DEVICE)
        self.alpha_bar   = build_alpha_bar(self.diffusion_steps).to(DEVICE)
        self.filename    = pathlib.Path(path).name


# ── Main application ───────────────────────────────────────────────────────────
class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Mario Path → Level Generator  [Dual Model — Mamba vs Attention]")
        self.root.configure(bg="#0b0b18")

        self.slot_a = ModelSlot()
        self.slot_b = ModelSlot()
        self.active_slot_var = tk.StringVar(value="A")

        self.path_grid        = [[False] * GRID_COLS for _ in range(GRID_ROWS)]
        self.generated_grid   = None
        self.is_generated     = False
        self.drawing          = False
        self.patch_enemy_bias = {i: 0.0 for i in range(NUM_PATCHES)}
        self.selected_patch   = 0

        # Track last used seed/difficulty for status display
        self._last_seed       = None
        self._last_difficulty = None

        self.cell_rects     = [[None] * GRID_COLS for _ in range(GRID_ROWS)]
        self.patch_overlays = [None] * NUM_PATCHES

        self._build_ui()
        self._build_cells()
        self._build_patch_overlays()
        self._refresh_patch_ui()
        self._refresh_model_ui()

    @property
    def active_slot(self) -> ModelSlot:
        return self.slot_a if self.active_slot_var.get() == "A" else self.slot_b

    def _build_ui(self):
        BG  = "#0b0b18"
        btn = dict(relief=tk.FLAT, padx=10, pady=6,
                   font=("Courier", 10, "bold"), cursor="hand2",
                   activeforeground="#ffffff")

        # ── Model selector bar ────────────────────────────────────────────────
        model_bar = tk.Frame(self.root, bg="#0d0d22", pady=8, padx=14)
        model_bar.pack(side=tk.TOP, fill=tk.X)

        tk.Label(model_bar, text="MODELS",
                 bg="#0d0d22", fg="#555577",
                 font=("Courier", 8, "bold"), padx=6).pack(side=tk.LEFT)

        self.slot_a_frame = tk.Frame(model_bar, bg="#0a1a2a",
                                     highlightbackground=MODEL_A_COLOR,
                                     highlightthickness=1, padx=8, pady=4)
        self.slot_a_frame.pack(side=tk.LEFT, padx=(8, 4))

        self.radio_a = tk.Radiobutton(
            self.slot_a_frame, text="Model A",
            variable=self.active_slot_var, value="A",
            command=self._refresh_model_ui,
            bg="#0a1a2a", fg=MODEL_A_COLOR, selectcolor="#0a1a2a",
            activebackground="#0a1a2a", activeforeground=MODEL_A_COLOR,
            font=("Courier", 10, "bold"),
        )
        self.radio_a.pack(side=tk.LEFT)

        tk.Button(self.slot_a_frame, text="📂 Load",
                  command=lambda: self.load_model("A"),
                  bg="#0a1a2a", fg=MODEL_A_COLOR,
                  activebackground="#102030", **btn).pack(side=tk.LEFT, padx=(6, 0))

        self.label_a = tk.Label(self.slot_a_frame, text="—  not loaded",
                                bg="#0a1a2a", fg="#2a3a4a",
                                font=("Courier", 9), padx=6)
        self.label_a.pack(side=tk.LEFT)

        tk.Label(model_bar, text="  VS  ",
                 bg="#0d0d22", fg="#333355",
                 font=("Courier", 11, "bold")).pack(side=tk.LEFT, padx=4)

        self.slot_b_frame = tk.Frame(model_bar, bg="#1a0a2a",
                                     highlightbackground=MODEL_B_COLOR,
                                     highlightthickness=1, padx=8, pady=4)
        self.slot_b_frame.pack(side=tk.LEFT, padx=(4, 16))

        self.radio_b = tk.Radiobutton(
            self.slot_b_frame, text="Model B",
            variable=self.active_slot_var, value="B",
            command=self._refresh_model_ui,
            bg="#1a0a2a", fg=MODEL_B_COLOR, selectcolor="#1a0a2a",
            activebackground="#1a0a2a", activeforeground=MODEL_B_COLOR,
            font=("Courier", 10, "bold"),
        )
        self.radio_b.pack(side=tk.LEFT)

        tk.Button(self.slot_b_frame, text="📂 Load",
                  command=lambda: self.load_model("B"),
                  bg="#1a0a2a", fg=MODEL_B_COLOR,
                  activebackground="#200a3a", **btn).pack(side=tk.LEFT, padx=(6, 0))

        self.label_b = tk.Label(self.slot_b_frame, text="—  not loaded",
                                bg="#1a0a2a", fg="#3a2a4a",
                                font=("Courier", 9), padx=6)
        self.label_b.pack(side=tk.LEFT)

        # ── Action buttons ─────────────────────────────────────────────────────
        top = tk.Frame(self.root, bg=BG, pady=8)
        top.pack(side=tk.TOP, fill=tk.X, padx=14)

        tk.Button(top, text="🗑  Clear", command=self.clear,
                  bg="#1e1e40", fg="#9999cc", activebackground="#2a2a5a",
                  **btn).pack(side=tk.LEFT, padx=(0, 8))

        # ── Auto Path button ───────────────────────────────────────────────────
        tk.Button(top, text="🎲  Auto Path",
                  command=self.open_seed_dialog,
                  bg="#1a1a00", fg="#ffdd55",
                  activebackground="#2a2a00",
                  **btn).pack(side=tk.LEFT, padx=(0, 8))

        self.reset_btn = tk.Button(top, text="↩  Draw Again", command=self.reset_to_draw,
                                   bg="#3a2200", fg="#ffaa33",
                                   activebackground="#553300", **btn)
        self.sprite_btn = tk.Button(top, text="🎮  Show Sprites", command=self.show_sprites,
                                    bg="#1a0a3a", fg="#bd93f9",
                                    activebackground="#2a1060", **btn)

        tk.Button(top, text="⚡  Generate Level", command=self.generate,
                  bg="#0e4a28", fg="#00ff88", activebackground="#166638",
                  **btn).pack(side=tk.RIGHT)
        tk.Label(top, text="Left-drag: paint path   Right-drag: erase",
                 bg=BG, fg="#2a2a44", font=("Courier", 8)).pack(side=tk.RIGHT, padx=14)

        # ── Legend ─────────────────────────────────────────────────────────────
        legend_frame = tk.Frame(self.root, bg=BG)
        legend_frame.pack(side=tk.TOP, fill=tk.X, padx=14, pady=(0, 4))
        for label, color in [
            ("path (x)", "#00d4ff"), ("ground (X)", "#4a3728"),
            ("brick (S)", "#8b6914"), ("? block", "#f5c518"),
            ("Q block",  "#e8a000"), ("enemy (E)", "#c0392b"),
            ("pipe",     "#27ae60"), ("coin (o)",  "#f39c12"),
            ("air (-)",  "#1a1a2e"),
        ]:
            tk.Label(legend_frame, text="  ", bg=color, width=2).pack(side=tk.LEFT, padx=(0, 2), pady=2)
            tk.Label(legend_frame, text=label + "  ", bg=BG, fg="#555577",
                     font=("Courier", 8)).pack(side=tk.LEFT)

        # ── Difficulty indicator ───────────────────────────────────────────────
        self.diff_indicator_var = tk.StringVar(value="")
        tk.Label(legend_frame, textvariable=self.diff_indicator_var,
                 bg=BG, fg="#ffdd55", font=("Courier", 8, "bold"), padx=12,
                 ).pack(side=tk.RIGHT)

        # ── Canvas ─────────────────────────────────────────────────────────────
        canvas_frame = tk.Frame(self.root, bg=BG)
        canvas_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=14, pady=(0, 0))

        h_scroll = tk.Scrollbar(canvas_frame, orient=tk.HORIZONTAL,
                                 bg="#111128", troughcolor="#0b0b18", activebackground="#2a2a50")
        h_scroll.pack(side=tk.BOTTOM, fill=tk.X)

        screen_w = self.root.winfo_screenwidth()
        canvas_w = min(GRID_COLS * CELL_SIZE, screen_w - 60)
        canvas_h = GRID_ROWS * CELL_SIZE

        self.canvas = tk.Canvas(
            canvas_frame, width=canvas_w, height=canvas_h,
            scrollregion=(0, 0, GRID_COLS * CELL_SIZE, canvas_h),
            bg=AIR_COLOR, highlightthickness=0,
            xscrollcommand=h_scroll.set,
        )
        self.canvas.pack(side=tk.TOP)
        h_scroll.config(command=self.canvas.xview)

        self.canvas.bind("<ButtonPress-1>",   self._on_canvas_press)
        self.canvas.bind("<B1-Motion>",        self._draw_move)
        self.canvas.bind("<ButtonRelease-1>", self._draw_stop)
        self.canvas.bind("<ButtonPress-3>",   self._erase_start)
        self.canvas.bind("<B3-Motion>",        self._erase_move)

        # ── Patch enemy bias bar ───────────────────────────────────────────────
        bias_bar = tk.Frame(self.root, bg="#0d0d20", pady=6)
        bias_bar.pack(side=tk.TOP, fill=tk.X, padx=14, pady=(4, 0))

        tk.Label(bias_bar, text="PATCH ENEMY BIAS",
                 bg="#0d0d20", fg="#c0392b",
                 font=("Courier", 8, "bold"), padx=8).pack(side=tk.LEFT)
        tk.Label(bias_bar, text="click patch to select →",
                 bg="#0d0d20", fg="#2a2a44",
                 font=("Courier", 8), padx=4).pack(side=tk.LEFT)

        self.patch_btns = []
        for i in range(NUM_PATCHES):
            col_start = i * PATCH_SIZE
            col_end   = min(col_start + PATCH_SIZE - 1, GRID_COLS - 1)
            b = tk.Button(
                bias_bar,
                text=f"P{i+1}\n{col_start}–{col_end}",
                command=lambda idx=i: self.select_patch(idx),
                bg="#1e1e35", fg="#555577",
                relief=tk.FLAT, padx=8, pady=4,
                font=("Courier", 8, "bold"), cursor="hand2",
                activeforeground="#ffffff", activebackground="#2a0010",
            )
            b.pack(side=tk.LEFT, padx=(0, 4))
            self.patch_btns.append(b)

        tk.Label(bias_bar, text="  enemy bias:",
                 bg="#0d0d20", fg="#888899",
                 font=("Courier", 9), padx=6).pack(side=tk.LEFT)

        self.bias_var = tk.StringVar(value="0.0")
        self.bias_entry = tk.Entry(
            bias_bar, textvariable=self.bias_var,
            width=7, bg="#1e1e35", fg="#c0392b",
            insertbackground="#c0392b",
            relief=tk.FLAT, font=("Courier", 12, "bold"),
            justify=tk.CENTER,
        )
        self.bias_entry.pack(side=tk.LEFT, padx=(0, 6), ipady=4)
        self.bias_entry.bind("<Return>",   self._on_bias_changed)
        self.bias_entry.bind("<FocusOut>", self._on_bias_changed)

        tk.Label(bias_bar,
                 text="  (0 = neutral  |  positive = more enemies  |  negative = suppress — press Enter to apply)",
                 bg="#0d0d20", fg="#2a2a44", font=("Courier", 7)
                 ).pack(side=tk.LEFT, padx=8)

        # ── Status bar ─────────────────────────────────────────────────────────
        self.status_var = tk.StringVar(value="Load models A and/or B, draw a path (or use 🎲 Auto Path), then hit Generate.")
        tk.Label(self.root, textvariable=self.status_var,
                 bg="#070710", fg="#44446a",
                 font=("Courier", 9), anchor=tk.W, padx=14, pady=5
                 ).pack(side=tk.BOTTOM, fill=tk.X)

    def _build_cells(self):
        for row in range(GRID_ROWS):
            for col in range(GRID_COLS):
                x0  = col * CELL_SIZE
                y0  = row * CELL_SIZE
                rid = self.canvas.create_rectangle(
                    x0, y0, x0 + CELL_SIZE, y0 + CELL_SIZE,
                    fill=AIR_COLOR, outline=GRID_LINE, width=1,
                )
                self.cell_rects[row][col] = rid

    def _build_patch_overlays(self):
        canvas_h = GRID_ROWS * CELL_SIZE
        for i in range(NUM_PATCHES):
            x0  = i * PATCH_SIZE * CELL_SIZE
            x1  = min((i + 1) * PATCH_SIZE * CELL_SIZE, GRID_COLS * CELL_SIZE)
            oid = self.canvas.create_rectangle(
                x0, 0, x1, canvas_h,
                fill="", outline=PATCH_IDLE_COLOR, width=2,
            )
            self.patch_overlays[i] = oid
            self.canvas.tag_raise(oid)

    def _refresh_model_ui(self):
        is_a_active = self.active_slot_var.get() == "A"
        self.slot_a_frame.config(
            highlightbackground=MODEL_A_COLOR if is_a_active else "#1a1a30",
            highlightthickness=2 if is_a_active else 1,
        )
        self.slot_b_frame.config(
            highlightbackground=MODEL_B_COLOR if not is_a_active else "#1a1a30",
            highlightthickness=2 if not is_a_active else 1,
        )

    def _update_slot_label(self, slot_name: str):
        slot  = self.slot_a if slot_name == "A" else self.slot_b
        label = self.label_a if slot_name == "A" else self.label_b
        color = MODEL_A_COLOR if slot_name == "A" else MODEL_B_COLOR
        bg    = "#0a1a2a" if slot_name == "A" else "#1a0a2a"
        arch_tag = f"[{slot.arch}]" if slot.arch else ""
        label.config(text=f"✓  {slot.filename}  {arch_tag}", fg=color, bg=bg)

    def select_patch(self, idx):
        self.selected_patch = idx
        self._refresh_patch_ui()

    def _refresh_patch_ui(self):
        for i, btn in enumerate(self.patch_btns):
            if i == self.selected_patch:
                btn.config(bg="#3a0010", fg="#ff5555")
            else:
                btn.config(bg="#1e1e35", fg="#555577")

        for i, oid in enumerate(self.patch_overlays):
            if i == self.selected_patch:
                self.canvas.itemconfig(oid, outline=PATCH_SEL_COLOR, width=2,
                                       fill="#ff0000", stipple="gray12")
            elif self.patch_enemy_bias.get(i, 0.0) != 0.0:
                self.canvas.itemconfig(oid, outline="#883333", width=1,
                                       fill="#ff0000", stipple="gray12")
            else:
                self.canvas.itemconfig(oid, outline=PATCH_IDLE_COLOR, width=2,
                                       fill="", stipple="")

        self.bias_var.set(str(self.patch_enemy_bias.get(self.selected_patch, 0.0)))
        self._update_bias_color()

    def _on_bias_changed(self, _=None):
        try:
            val = float(self.bias_var.get())
        except ValueError:
            val = 0.0
        self.bias_var.set(str(val))
        self.patch_enemy_bias[self.selected_patch] = val
        self._refresh_patch_ui()

    def _update_bias_color(self):
        val   = self.patch_enemy_bias.get(self.selected_patch, 0.0)
        color = "#c0392b" if val > 0 else ("#5599ff" if val < 0 else "#888899")
        self.bias_entry.config(fg=color)

    def _color_for(self, row, col):
        if self.is_generated:
            return TILE_COLOR_MAP.get(self.generated_grid[row][col], DEFAULT_COLOR)
        return PATH_COLOR if self.path_grid[row][col] else AIR_COLOR

    def _repaint_cell(self, row, col):
        self.canvas.itemconfig(self.cell_rects[row][col], fill=self._color_for(row, col))

    def _repaint_all(self):
        for r in range(GRID_ROWS):
            for c in range(GRID_COLS):
                self._repaint_cell(r, c)

    def _to_cell(self, event):
        cx  = self.canvas.canvasx(event.x)
        col = max(0, min(GRID_COLS - 1, int(cx // CELL_SIZE)))
        row = max(0, min(GRID_ROWS - 1, int(event.y // CELL_SIZE)))
        return row, col

    def _set_path(self, row, col, value):
        if self.is_generated or self.path_grid[row][col] == value:
            return
        self.path_grid[row][col] = value
        self._repaint_cell(row, col)

    def _on_canvas_press(self, e):
        cx            = self.canvas.canvasx(e.x)
        patch_clicked = max(0, min(NUM_PATCHES - 1, int(cx // (PATCH_SIZE * CELL_SIZE))))
        self.select_patch(patch_clicked)
        self.drawing = True
        self._set_path(*self._to_cell(e), True)

    def _draw_move(self, e):
        if self.drawing:
            self._set_path(*self._to_cell(e), True)

    def _draw_stop(self, e):
        self.drawing = False

    def _erase_start(self, e): self._set_path(*self._to_cell(e), False)
    def _erase_move(self, e):  self._set_path(*self._to_cell(e), False)

    # ── NEW: Seeded path dialog ────────────────────────────────────────────────
    def open_seed_dialog(self):
        if self.is_generated:
            if not messagebox.askyesno(
                "Auto Path",
                "A level has already been generated.\n"
                "Opening Auto Path will let you redraw.\n\nContinue?"
            ):
                return
            self.reset_to_draw()

        dialog = SeedDialog(self.root)
        self.root.wait_window(dialog)

        if dialog.result_grid is not None:
            self.path_grid = dialog.result_grid
            d = dialog.difficulty.get()
            s = dialog.seed.get()
            self._last_difficulty = d
            self._last_seed       = s
            self.diff_indicator_var.set(f"🎲 diff={d}/9  seed={s}")
            self._repaint_all()
            cells = sum(
                self.path_grid[r][c]
                for r in range(GRID_ROWS) for c in range(GRID_COLS)
            )
            self.status_var.set(
                f"Auto path applied — difficulty {d}/9 · seed {s} · "
                f"{cells} path cells.  Hit ⚡ Generate Level to continue."
            )
        else:
            self.status_var.set("Auto path cancelled.")

    # ── Actions ────────────────────────────────────────────────────────────────
    def clear(self):
        self.path_grid        = [[False] * GRID_COLS for _ in range(GRID_ROWS)]
        self.generated_grid   = None
        self.is_generated     = False
        self.patch_enemy_bias = {i: 0.0 for i in range(NUM_PATCHES)}
        self._last_seed       = None
        self._last_difficulty = None
        self.diff_indicator_var.set("")
        self.reset_btn.pack_forget()
        self.sprite_btn.pack_forget()
        self._repaint_all()
        self._refresh_patch_ui()
        self.status_var.set("Cleared.")

    def reset_to_draw(self):
        self.generated_grid = None
        self.is_generated   = False
        self.reset_btn.pack_forget()
        self.sprite_btn.pack_forget()
        self._repaint_all()
        self.status_var.set("Back to drawing mode — path and biases preserved.")

    def load_model(self, slot_name: str):
        if not MAMBA_AVAILABLE:
            messagebox.showerror("mambapy not installed",
                                 "Install it first:\n\npip install mambapy")
            return

        path = filedialog.askdirectory(
            title=f"Select checkpoint directory for Model {slot_name}"
        )
        if not path:
            path = filedialog.askopenfilename(
                title=f"Select checkpoint file for Model {slot_name}",
                filetypes=[("PyTorch checkpoint", "*.pt *.pth"), ("All files", "*.*")]
            )
        if not path:
            return

        slot = self.slot_a if slot_name == "A" else self.slot_b

        try:
            self.status_var.set(f"Loading Model {slot_name}…")
            self.root.update()
            slot.load(path)
            slot.model.to(DEVICE)
            self._update_slot_label(slot_name)

            has_enemy = "E" in slot.tile_to_index
            self.status_var.set(
                f"Model {slot_name} ready — arch: {slot.arch}  |  "
                f"{slot.num_tile_types} tile types  |  {DEVICE}  |  "
                f"enemy tile {'✓' if has_enemy else '✗ (bias inactive)'}  |  "
                f"tiles: {list(slot.tile_to_index.keys())}"
            )

            if slot_name == "A" and not self.slot_b.is_loaded:
                self.active_slot_var.set("A")
            elif slot_name == "B" and not self.slot_a.is_loaded:
                self.active_slot_var.set("B")

            self._refresh_model_ui()

        except Exception as exc:
            messagebox.showerror(f"Load failed (Model {slot_name})", str(exc))
            self.status_var.set(f"Failed to load Model {slot_name}.")

    def generate(self):
        slot      = self.active_slot
        slot_name = self.active_slot_var.get()

        if not slot.is_loaded:
            messagebox.showwarning(
                "No model selected",
                f"Model {slot_name} is not loaded yet.\n"
                "Load it via the model bar at the top, or switch to the other slot."
            )
            return

        if not any(self.path_grid[r][c] for r in range(GRID_ROWS) for c in range(GRID_COLS)):
            messagebox.showwarning("No path", "Draw a path first (or use 🎲 Auto Path).")
            return

        num_patches = math.ceil(GRID_COLS / PATCH_SIZE)
        result      = [[AIR_TILE] * (num_patches * PATCH_SIZE) for _ in range(GRID_ROWS)]

        try:
            for p in range(num_patches):
                col_start = p * PATCH_SIZE
                path_mask = torch.zeros(PATCH_SIZE, PATCH_SIZE)
                for r in range(PATCH_SIZE):
                    for c in range(PATCH_SIZE):
                        sc = col_start + c
                        if sc < GRID_COLS and self.path_grid[r][sc]:
                            path_mask[r][c] = 1.0

                bias = self.patch_enemy_bias.get(p, 0.0)
                self.status_var.set(
                    f"[Model {slot_name} / {slot.arch}]  "
                    f"Generating patch {p+1}/{num_patches}  (enemy bias={bias:+.1f})"
                )
                self.root.update()

                tile_ids, path_flags = run_generation(
                    path_mask, slot.model, slot.alpha_bar,
                    slot.tile_to_index, slot.num_tile_types,
                    slot.diffusion_steps, enemy_bias=bias,
                )
                patch_grid = decode_patch(tile_ids, path_flags, slot.index_to_tile)
                for r in range(PATCH_SIZE):
                    for c in range(PATCH_SIZE):
                        result[r][col_start + c] = patch_grid[r][c]

            self.generated_grid = [row[:GRID_COLS] for row in result]
            self.is_generated   = True
            self._repaint_all()
            self.reset_btn.pack(side=tk.LEFT, padx=(0, 8))

            bias_summary = "  ".join(
                f"P{i+1}:{self.patch_enemy_bias[i]:+.1f}" for i in range(num_patches)
            )
            seed_info = ""
            if self._last_difficulty is not None:
                seed_info = f"  |  diff={self._last_difficulty} seed={self._last_seed}"
            done_msg = (
                f"Generated with Model {slot_name} [{slot.arch}]!  "
                f"[{bias_summary}]{seed_info}"
            )

            if MARIOGPT_AVAILABLE:
                self.sprite_btn.pack(side=tk.LEFT, padx=(0, 8))
                self.status_var.set(done_msg + "  Hit 🎮 Show Sprites to render with real tiles.")
                self.show_sprites()
            else:
                self.status_var.set(done_msg)

        except Exception as exc:
            messagebox.showerror("Generation failed", str(exc))
            self.status_var.set("Generation failed.")

    def show_sprites(self):
        if not MARIOGPT_AVAILABLE:
            messagebox.showwarning("mario-gpt not installed",
                                   "Install it with:\n\npip install mario-gpt")
            return
        if self.generated_grid is None:
            messagebox.showwarning("No level", "Generate a level first.")
            return
        try:
            self.status_var.set("Rendering sprites…")
            self.root.update()
            open_sprite_viewer(self.root, self.generated_grid)
            self.status_var.set("Sprite viewer opened.")
        except Exception as exc:
            messagebox.showerror("Sprite render failed", str(exc))
            self.status_var.set("Sprite rendering failed.")


# ── Run ────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    root = tk.Tk()
    root.geometry("1280x620")
    root.resizable(True, True)
    App(root)
    root.mainloop()