from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class GraphicsApiDetection:
    api: str
    proxy: str | None
    confidence: float
    evidence: tuple[str, ...]


_SIGNALS = {
    b"d3d12.dll": ("dxgi", "DirectX 12", 7),
    b"d3d12createdevice": ("dxgi", "DirectX 12", 9),
    b"d3d11.dll": ("dxgi", "DirectX 11", 7),
    b"d3d11createdevice": ("dxgi", "DirectX 11", 9),
    b"d3d10.dll": ("dxgi", "DirectX 10", 7),
    b"d3d10createdevice": ("dxgi", "DirectX 10", 9),
    b"dxgi.dll": ("dxgi", "DirectX 10/11/12", 4),
    b"createdxgifactory": ("dxgi", "DirectX 10/11/12", 6),
    b"d3d9.dll": ("d3d9", "DirectX 9", 8),
    b"direct3dcreate9": ("d3d9", "DirectX 9", 10),
    b"opengl32.dll": ("opengl", "OpenGL", 8),
    b"wglcreatecontext": ("opengl", "OpenGL", 10),
    b"vulkan-1.dll": ("vulkan", "Vulkan", 8),
    b"vkcreateinstance": ("vulkan", "Vulkan", 10),
}

_PROXIES = {"dxgi": "dxgi.dll", "d3d9": "d3d9.dll", "opengl": "opengl32.dll", "vulkan": "vulkan-1.dll"}
_COMPANION_NAMES = ("unityplayer", "gameassembly", "engine", "render", "graphics", "game")
_INJECTABLE_DLLS = {
    "dxgi.dll", "d3d9.dll", "d3d10.dll", "d3d11.dll", "opengl32.dll",
    "reshade32.dll", "reshade64.dll", "vulkan-1.dll",
}


def _signals_in(path: Path, limit: int) -> set[bytes]:
    found: set[bytes] = set()
    patterns = tuple(_SIGNALS)
    longest = max(map(len, patterns))
    remaining = limit
    carry = b""
    try:
        with path.open("rb") as source:
            while remaining > 0 and len(found) < len(patterns):
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                data = carry + chunk.lower()
                found.update(pattern for pattern in patterns if pattern in data)
                carry = data[-(longest - 1):]
    except OSError:
        return set()
    return found


def _candidate_files(executable: Path) -> list[Path]:
    candidates = [executable]
    try:
        dlls = [
            path for path in executable.parent.iterdir()
            if path.is_file()
            and path.suffix.casefold() == ".dll"
            and path.name.casefold() not in _INJECTABLE_DLLS
            and any(marker in path.name.casefold() for marker in _COMPANION_NAMES)
        ]
    except OSError:
        return candidates
    prioritized = sorted(
        dlls,
        key=lambda path: (
            path.name.casefold(),
        ),
    )
    candidates.extend(prioritized[:16])
    return candidates


def _d3d12_runtime(install_dir: Path | None) -> Path | None:
    if not install_dir or not install_dir.is_dir():
        return None
    try:
        return next(install_dir.rglob("D3D12Core.dll"), None)
    except OSError:
        return None


def detect_graphics_api(executable: Path, install_dir: Path | None = None) -> GraphicsApiDetection | None:
    """Conservatively infer a Windows renderer from bounded binary string evidence."""
    if not executable.is_file():
        return None
    scores: dict[str, int] = {}
    labels: dict[str, dict[str, int]] = {}
    evidence: dict[str, list[str]] = {}
    for index, path in enumerate(_candidate_files(executable)):
        signals = _signals_in(path, 512 * 1024 * 1024 if index == 0 else 64 * 1024 * 1024)
        weight = 2 if index == 0 else 1
        seen_groups: set[str] = set()
        for signal in signals:
            group, label, value = _SIGNALS[signal]
            scores[group] = scores.get(group, 0) + value * weight
            labels.setdefault(group, {})[label] = labels.setdefault(group, {}).get(label, 0) + value * weight
            if group not in seen_groups:
                evidence.setdefault(group, []).append(path.name)
                seen_groups.add(group)
    runtime = _d3d12_runtime(install_dir)
    if runtime:
        scores["dxgi"] = scores.get("dxgi", 0) + 14
        labels.setdefault("dxgi", {})["DirectX 12"] = labels.setdefault("dxgi", {}).get("DirectX 12", 0) + 14
        evidence.setdefault("dxgi", []).append(runtime.name)
    if not scores:
        return None
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    group, score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    # Multi-renderer engines commonly reference every API. Do not make a choice
    # unless the leading renderer has materially stronger evidence.
    if score < 8 or (runner_up and score < runner_up * 1.35):
        return None
    api_scores = labels[group]
    if group == "dxgi":
        # DXGI alone identifies the proxy family, not the actual DirectX version.
        # Require version-specific evidence before presenting a detected API.
        api_scores = {key: value for key, value in api_scores.items() if key != "DirectX 10/11/12"}
        if not api_scores:
            return None
        api_ranked = sorted(api_scores.items(), key=lambda item: item[1], reverse=True)
        if len(api_ranked) > 1 and api_ranked[0][1] == api_ranked[1][1]:
            return None
        api = api_ranked[0][0]
    else:
        api = max(api_scores.items(), key=lambda item: item[1])[0]
    confidence = min(0.99, 0.55 + min(0.35, (score - runner_up) / max(score, 1) * 0.4) + min(0.09, score / 100))
    return GraphicsApiDetection(
        api=api,
        proxy=_PROXIES.get(group),
        confidence=confidence,
        evidence=tuple(evidence.get(group, ())[:3]),
    )
