from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import math
import random
import torch
import torch.nn as nn

try:
    from mario_dual_model_generator import (
        load_checkpoint, build_model_from_checkpoint, run_generation, decode_patch, build_alpha_bar,
        DEVICE, GRID_COLS, GRID_ROWS, PATCH_SIZE, AIR_TILE, generate_seeded_path
    )
except ImportError as e:
    raise RuntimeError(f"Could not import generation logic: {e}")

app = FastAPI(title="Mario GPT Backend API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

loaded_models = {}

class LoadModelRequest(BaseModel):
    model_path: str
    slot_name: str = "A"

DIFFICULTY_LABELS = [
    "0 — Flat & Peaceful", "1 — Very Gentle Waves", "2 — Smooth & Sweeping",
    "3 — Rolling Hills",  "4 — Moderate Waves",   "5 — Pronounced Hills",
    "6 — Steep Waves",    "7 — Aggressive Terrain", "8 — Sharp Spikes",
    "9 — Maximum Chaos",
]

class GenerateRequest(BaseModel):
    difficulty: float = 0.3
    seed: int = 0
    use_auto_path: bool = True
    path_grid: list[list[bool]] | None = None
    slot_name: str = "A"
    patch_enemy_bias: dict[str, float] = {}

@app.get("/")
def home():
    return {"message": "Backend Running"}

@app.post("/api/load_model")
def api_load_model(req: LoadModelRequest):
    try:
        ckpt = load_checkpoint(req.model_path)
        tile_to_index = ckpt["tile_to_index"]
        index_to_tile = ckpt["index_to_tile"]
        num_tile_types = ckpt["num_tile_types"]
        diffusion_steps = ckpt["diffusion_steps"]
        model, arch = build_model_from_checkpoint(ckpt)
        model.to(DEVICE)
        alpha_bar = build_alpha_bar(diffusion_steps).to(DEVICE)
        
        loaded_models[req.slot_name] = {
            "model": model, "alpha_bar": alpha_bar, "tile_to_index": tile_to_index,
            "index_to_tile": index_to_tile, "num_tile_types": num_tile_types,
            "diffusion_steps": diffusion_steps, "arch": arch
        }
        return {"status": "success", "arch": arch}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/generate")
def api_generate(req: GenerateRequest):
    if req.slot_name not in loaded_models:
        raise HTTPException(status_code=400, detail=f"Model slot '{req.slot_name}' not loaded.")
        
    slot = loaded_models[req.slot_name]
    
    # Convert game difficulty (0.0 → 1.0) to model difficulty (0 → 9)
    game_diff = max(0.0, min(1.0, req.difficulty))
    difficulty = int(round(game_diff * 9))

    used_seed  = req.seed if req.seed > 0 else random.randint(1, 99999)

    print(f"\n[API] /generate REQUEST RECEIVED ===")
    print(f"  game_difficulty: {game_diff:.2f} (0.0-1.0)")
    print(f"  model_difficulty: {difficulty} (0-9)")
    print(f"  seed: {used_seed}")
    print(f"  auto_path: {req.use_auto_path}")

    if req.use_auto_path or not req.path_grid:
        path_grid = generate_seeded_path(difficulty, used_seed, GRID_ROWS, GRID_COLS)
        print(f"  [✓] Generated auto path with difficulty {difficulty}")
    else:
        path_grid = req.path_grid
        print(f"  [✓] Using manual path_grid")
    
    num_patches = math.ceil(GRID_COLS / PATCH_SIZE)
    result = [[AIR_TILE] * (num_patches * PATCH_SIZE) for _ in range(GRID_ROWS)]

    try:
        for p in range(num_patches):
            col_start = p * PATCH_SIZE
            path_mask = torch.zeros(PATCH_SIZE, PATCH_SIZE)
            for r in range(PATCH_SIZE):
                for c in range(PATCH_SIZE):
                    sc = col_start + c
                    if sc < GRID_COLS and path_grid[r][sc]:
                        path_mask[r][c] = 1.0

            bias = req.patch_enemy_bias.get(str(p), 0.0)
            tile_ids, path_flags = run_generation(
                path_mask, slot["model"], slot["alpha_bar"],
                slot["tile_to_index"], slot["num_tile_types"],
                slot["diffusion_steps"], enemy_bias=bias,
                num_inference_steps=200
            )
            patch_grid_decoded = decode_patch(tile_ids, path_flags, slot["index_to_tile"])
            for r in range(PATCH_SIZE):
                for c in range(PATCH_SIZE):
                    result[r][col_start + c] = patch_grid_decoded[r][c]

        generated_grid = [row[:GRID_COLS] for row in result]
        
        # Format as string grid for Godot Level_1.gd parsing (joined with \n)
        level_as_strings = ["".join(row) for row in generated_grid]
        grid_string = "\n".join(level_as_strings)
        
        print(f"  [✓] Level generation complete")
        print(f"[API] /generate RESPONSE SENT ===\n")
        
        return {
            "status": "success",
            "grid_string": grid_string,
            "difficulty": game_diff,
            "difficulty_label": DIFFICULTY_LABELS[difficulty],
            "model_difficulty": difficulty,
            "seed": used_seed,
        }
        
    except Exception as e:
        print(f"  [✗] ERROR: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
