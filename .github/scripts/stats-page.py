#!/usr/bin/env python3
"""
Stats SVG generator — FirstEverTech profile
Outputs:
  assets/github-downloads.svg    – Rep1/Rep2/Rep3/Rep4 + Total, release + mention markers, stats
  assets/psgallery-downloads.svg – Rep1/Rep2, release + mention markers, stats
  assets/stars.svg               – daily stars total, stats
  assets/followers.svg           – daily follower delta, stats
  assets/profile-views.svg       – daily profile traffic, stats
"""
import os, sys, json, math, re, requests
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from datetime import datetime, timedelta, date, timezone
from pathlib import Path
from scipy.interpolate import PchipInterpolator
from collections import defaultdict

# ── Config ─────────────────────────────────────────────────────────────────
USERNAME     = os.environ.get("GH_USERNAME", "FirstEverTech")
TOKEN        = os.environ.get("GITHUB_TOKEN", "")
PROFILE_REPO = f"{USERNAME}/{USERNAME}"

HEADERS = {
    "Accept": "application/vnd.github.v3+json",
    "Authorization": f"Bearer {TOKEN}",
}

REPOS = {
    "Rep1": "FirstEverTech/Universal-Intel-Chipset-Updater",
    "Rep2": "FirstEverTech/Universal-Intel-WiFi-BT-Updater",
    "Rep3": "FirstEverTech/Universal-Windows-Wallpaper-Changer",
    "Rep4": "FirstEverTech/Strata-AVX-Installer",
}

# Releases that are NOT counted as downloads. Empty = everything is counted,
# including the Rep3 "wallpapers" release (photo downloads are counted too).
# To exclude it: EXCLUDE_RELEASE_TAGS = {"Rep3": {"wallpapers"}}
EXCLUDE_RELEASE_TAGS: dict[str, set] = {}

PS_MODULES = {
    "Rep1": os.environ.get("PS_REP1_MODULE", "universal-intel-chipset-device-updater"),
    "Rep2": os.environ.get("PS_REP2_MODULE", "universal-intel-wifi-bt-driver-updater"),
}

HISTORY_FILE  = Path("assets/data/stats_history.json")
RELEASES_FILE = Path("assets/releases.conf")
MENTIONS_FILE = Path("assets/mentions.conf")
ASSETS_DIR    = Path("assets")
DAYS = 31
TODAY = date.today()

# ── Color palette ──────────────────────────────────────────────────────────
BLUE     = "#58a6ff"
LINE     = "#1f6feb"
GRID_MAJ = "#283d58"
AVG_COLOR = "#ff6b6b"          # różowy (średnia miesięczna)

REP_COLORS = {
    "Rep1":    "#1a73e8",      # granatowy
    "Rep2":    "#3fb950",      # zielony
    "Rep3":    "#a371f7",      # fioletowy
    "Rep4":    "#a371f7",      # fioletowy
    "Total":   "#e3b341",      # żółty (przerywana)
    "Average": "#ff6b6b",      # różowy (kropkowana)
}

# ── GitHub API ─────────────────────────────────────────────────────────────
def gh(path, params=None):
    r = requests.get(f"https://api.github.com{path}", headers=HEADERS,
                     params=params, timeout=30)
    r.raise_for_status()
    return r.json()

def fetch_followers() -> int:
    return gh(f"/users/{USERNAME}")["followers"]

def fetch_stars_total() -> int:
    return sum(gh(f"/repos/{full}")["stargazers_count"] for full in REPOS.values())


# ── FIX: paginacja w fetch_repo_downloads ──────────────────────────────────
def fetch_repo_downloads(full_repo: str, exclude_tags: set | None = None) -> int:
    exclude_tags = exclude_tags or set()
    total = 0
    page = 1
    while True:
        releases = gh(f"/repos/{full_repo}/releases",
                      {"per_page": 100, "page": page})
        if not releases:
            break
        total += sum(
            a.get("download_count", 0)
            for rel in releases
            if rel.get("tag_name") not in exclude_tags
            for a in rel.get("assets", [])
        )
        if len(releases) < 100:
            break
        page += 1
        if page > 50:  # safety limit
            break
    return total


def fetch_profile_views() -> list[tuple[date, int]]:
    try:
        data = gh(f"/repos/{PROFILE_REPO}/traffic/views")
        return [
            (datetime.fromisoformat(v["timestamp"].rstrip("Z")).date(), v["count"])
            for v in data.get("views", [])
        ]
    except Exception as e:
        print(f"[WARN] profile views: {e}", file=sys.stderr)
        return []

def fetch_psgallery(module: str) -> int:
    try:
        r = requests.get(
            "https://www.powershellgallery.com/api/v2/FindPackagesById()",
            params={"id": f"'{module}'"},
            timeout=30,
        )
        r.raise_for_status()
        counts = re.findall(r"<d:VersionDownloadCount[^>]*>(\d+)</d:VersionDownloadCount>", r.text)
        total = sum(int(c) for c in counts)
        print(f"[INFO] PSGallery {module}: versions={len(counts)} total={total}")
        return total
    except Exception as e:
        print(f"[WARN] PSGallery {module}: {e}", file=sys.stderr)
        return 0

# ── History ────────────────────────────────────────────────────────────────
def load_history() -> dict:
    if HISTORY_FILE.exists():
        return json.loads(HISTORY_FILE.read_text())
    return {}

def save_history(h: dict):
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(h, indent=2))

def rebase_stars_for_new_repos(h: dict):
    """A repo seen for the first time brings its existing stars into stars_total.
    Shift the recorded history by that amount, otherwise they show up as a one-day spike."""
    seen = {a for day in h.values() for a in day.get("gh_downloads", {})}
    if not seen:
        return
    for alias, full in REPOS.items():
        if alias in seen:
            continue
        base = gh(f"/repos/{full}")["stargazers_count"]
        for day in h.values():
            if "stars_total" in day:
                day["stars_total"] += base
        print(f"[INFO] new repo {alias} ({full}): stars_total history shifted by +{base}")

def take_snapshot(h: dict) -> dict:
    rebase_stars_for_new_repos(h)
    followers   = fetch_followers()
    stars       = fetch_stars_total()
    gh_dl       = {alias: fetch_repo_downloads(full, EXCLUDE_RELEASE_TAGS.get(alias))
                   for alias, full in REPOS.items()}
    ps_dl       = {alias: fetch_psgallery(mod)       for alias, mod  in PS_MODULES.items()}

    # Liczniki są kumulatywne – spadek = błędna odpowiedź API (np. HTTP 200 + pusta
    # lista release'ów) i zrobiłby gigantyczny skok w wykresie następnego dnia.
    # fetch_psgallery() zwraca 0 przy błędzie, więc to samo dotyczy PSGallery.
    for key, vals in (("gh_downloads", gh_dl), ("ps_downloads", ps_dl)):
        for alias in list(vals):
            known = max((day.get(key, {}).get(alias, 0) for day in h.values()), default=0)
            if vals[alias] < known:
                print(f"[WARN] {key}/{alias}: API={vals[alias]} < known {known}, keeping {known}",
                      file=sys.stderr)
                vals[alias] = known

    print(f"[INFO] {TODAY}  followers={followers}  stars={stars}")
    print(f"[INFO] gh_downloads={gh_dl}")
    print(f"[INFO] ps_downloads={ps_dl}")

    snap = {
        "followers":    followers,
        "stars_total":  stars,
        "gh_downloads": gh_dl,
        "ps_downloads": ps_dl,
    }

    existing = h.get(TODAY.isoformat(), {})
    h[TODAY.isoformat()] = {**existing, **snap}

    view_data = fetch_profile_views()
    print(f"[INFO] profile_views from API: {view_data}")
    for view_date, count in view_data:
        d_str = view_date.isoformat()
        if d_str not in h:
            h[d_str] = {}
        if count > 0 or "profile_views" not in h[d_str]:
            h[d_str]["profile_views"] = count

    return h

def _get_val(h: dict, day_key: str, key_path: tuple):
    node = h.get(day_key, {})
    for k in key_path:
        if not isinstance(node, dict):
            return None
        node = node.get(k)
    return node

def daily_delta(h: dict, *key_path, offset_days: int = 0) -> list[int]:
    sorted_keys = sorted(h.keys())
    start = TODAY - timedelta(days=DAYS - 1 + offset_days)
    result = []
    for i in range(DAYS):
        d_key = (start + timedelta(days=i)).isoformat()
        curr  = _get_val(h, d_key, key_path)
        prev  = next(
            (_get_val(h, k, key_path) for k in reversed(sorted_keys)
             if k < d_key and _get_val(h, k, key_path) is not None),
            None,
        )
        if curr is None or prev is None:
            result.append(0)
        else:
            result.append(max(0, curr - prev))
    return result

def full_daily_delta(h: dict, *key_path) -> list[int]:
    sorted_keys = sorted(h.keys())
    if not sorted_keys:
        return []
    start = date.fromisoformat(sorted_keys[0])
    n = (TODAY - start).days + 1
    result = []
    for i in range(n):
        d_key = (start + timedelta(days=i)).isoformat()
        curr  = _get_val(h, d_key, key_path)
        prev  = next(
            (_get_val(h, k, key_path) for k in reversed(sorted_keys)
             if k < d_key and _get_val(h, k, key_path) is not None),
            None,
        )
        if curr is None or prev is None:
            result.append(0)
        else:
            result.append(max(0, curr - prev))
    return result

def alltime_peak(h: dict, *key_path) -> float:
    vals = full_daily_delta(h, *key_path)
    if not vals:
        return 0.0
    done = vals[:-1] if len(vals) > 1 else vals
    return float(max(done)) if done else 0.0

def alltime_peak_multi(h: dict, key_paths: list[tuple]) -> float:
    series = [full_daily_delta(h, *kp) for kp in key_paths]
    series = [s for s in series if s]
    if not series:
        return 0.0
    totals = [sum(vals) for vals in zip(*series)]
    done = totals[:-1] if len(totals) > 1 else totals
    return float(max(done)) if done else 0.0

def date_range() -> list[date]:
    start = TODAY - timedelta(days=DAYS - 1)
    return [start + timedelta(days=i) for i in range(DAYS)]

# ── Annotation config files ────────────────────────────────────────────────
def _parse_conf(path: Path) -> list[tuple[str, date]]:
    if not path.exists():
        return []
    result = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"(\w+)\s*=\s*(\d{1,2})/(\d{2})(?:/(\d{4}))?$", line)
        if m:
            alias, day, month = m.group(1), int(m.group(2)), int(m.group(3))
            year = int(m.group(4)) if m.group(4) else TODAY.year
            try:
                result.append((alias, date(year, month, day)))
            except ValueError:
                pass
    return result

def load_releases() -> list[tuple[str, date]]:
    return _parse_conf(RELEASES_FILE)

def load_mentions() -> list[tuple[str, date]]:
    return _parse_conf(MENTIONS_FILE)

# ── Stats computation ──────────────────────────────────────────────────────
def compute_stats(counts: np.ndarray, prev_month_sum: float | None = None,
                  peak_alltime: float | None = None) -> tuple[str, str, str, str | None, str | None]:
    arr = counts.astype(float)
    done = arr[:-1]
    delta = done[-1] - done[-2] if len(done) >= 2 else 0.0
    avg7  = float(np.mean(done[-7:]))  if len(done) >= 7  else float(np.mean(done))
    avg31 = float(np.mean(done))
    delta_str = f"+{delta:.0f}" if delta >= 0 else f"{delta:.0f}"
    vs_month: str | None = None
    if prev_month_sum is not None:
        curr_sum = float(np.sum(done))
        diff = curr_sum - prev_month_sum
        sign = "+" if diff >= 0 else ""
        vs_month = f"{sign}{diff:.0f}"
    peak_str: str | None = None
    if peak_alltime is not None:
        peak_str = f"{peak_alltime:.0f}"
    return delta_str, f"{avg7:.1f}", f"{avg31:.1f}", vs_month, peak_str

def add_stats_bar(fig, counts: np.ndarray, y_pos: float = 0.04,
                  prev_month_sum: float | None = None,
                  peak_alltime: float | None = None):
    delta_str, avg7, avg31, vs_month, peak_str = compute_stats(
        counts, prev_month_sum=prev_month_sum, peak_alltime=peak_alltime)
    text = (
        f"▲ vs yesterday: {delta_str} / day"
        f"   │   ⌀ last 7 days: {avg7} / day"
        f"   │   ⌀ last 31 days: {avg31} / day"
    )
    if vs_month is not None:
        text += f"   │   vs last month: {vs_month} / month"
    if peak_str is not None:
        text += f"   │   Peak (all-time): {peak_str} / day"
    fig.text(0.5, y_pos, text, ha="center", va="bottom",
             color=BLUE, fontsize=7.5, fontfamily="DejaVu Sans", fontweight="bold")

# ── SVG draw animation ─────────────────────────────────────────────────────
def add_draw_animation(svg_path: Path):
    content = svg_path.read_text(encoding="utf-8")
    style = (
        "<style>\n"
        ".draw-line{stroke-dasharray:3000;stroke-dashoffset:3000;"
        "animation:draw 3s ease-out forwards}\n"
        "@keyframes draw{to{stroke-dashoffset:0}}\n"
        "</style>"
    )
    m = re.search(r"(<svg[^>]*>)", content, re.DOTALL)
    if m:
        content = content.replace(m.group(1), m.group(1) + "\n" + style, 1)
    else:
        content = content.replace("</svg>", style + "\n</svg>", 1)
    for color in [LINE] + list(REP_COLORS.values()):
        pat = rf'<path[^>]*stroke="{re.escape(color)}"[^>]*>'
        def add_cls(mo):
            o = mo.group(0)
            return (o.replace('class="', 'class="draw-line ', 1)
                    if 'class="' in o
                    else o.replace("<path", '<path class="draw-line"', 1))
        content = re.sub(pat, add_cls, content)
    svg_path.write_text(content, encoding="utf-8")

# ── Core plot helpers ──────────────────────────────────────────────────────
def base_fig(height: float = 3.8):
    fig, ax = plt.subplots(figsize=(10, height), dpi=150)
    fig.patch.set_facecolor("none")
    ax.set_facecolor("none")
    return fig, ax

def style_ax(ax, title: str, ylabel: str):
    ax.tick_params(axis="both", colors=BLUE, labelsize=7)
    for lbl in ax.get_xticklabels() + ax.get_yticklabels():
        lbl.set_fontweight("bold")
        lbl.set_color(BLUE)
    for sp in ax.spines.values():
        sp.set_edgecolor(GRID_MAJ)
    ax.set_title(title, color=BLUE, fontsize=10, fontweight="bold",
                 fontfamily="DejaVu Sans", pad=10)
    ax.set_ylabel(ylabel, color=BLUE, fontsize=8,
                  fontfamily="DejaVu Sans", fontweight="bold")
    ax.set_xlabel("Last Month", color=BLUE, fontsize=8,
                  fontfamily="DejaVu Sans", fontweight="bold",
                  labelpad=10)

def setup_x_axis(ax, dates: list[date]) -> np.ndarray:
    x_num = mdates.date2num([datetime.combine(d, datetime.min.time()) for d in dates])
    ax.xaxis.set_major_locator(mdates.DayLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d"))
    ax.tick_params(axis="x", pad=2)
    ax.grid(True, axis="x", color=GRID_MAJ, linewidth=0.7, linestyle=":")
    return x_num

def setup_y_axis(ax, y_max_val: float):
    N = 8
    if y_max_val <= 0:
        step = 1
    else:
        step = math.ceil(y_max_val / (N - 1))
    nice_max = step * (N - 1)
    if nice_max < N - 1:
        nice_max = N - 1
    ax.set_yticks(np.linspace(0, nice_max, N))
    ax.set_ylim(0, nice_max + step * 0.5)
    ax.grid(True, axis="y", color=GRID_MAJ, linewidth=0.7, linestyle=":")

def smooth(x_num: np.ndarray, y) -> tuple[np.ndarray, np.ndarray]:
    y = np.array(y, float)
    if len(x_num) < 3:
        return x_num, np.maximum(y, 0)
    interp = PchipInterpolator(x_num, y)
    xs = np.linspace(x_num[0], x_num[-1], 300)
    return xs, np.maximum(interp(xs), 0)

def save_svg(fig, out: Path):
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, format="svg", bbox_inches="tight",
                transparent=True, pad_inches=0.3)
    plt.close(fig)
    add_draw_animation(out)

# ── Annotation markers ─────────────────────────────────────────────────────
def _alias_to_short(alias: str, prefix: str) -> str:
    num = re.sub(r"(?i)rep", "", alias)
    return f"{prefix}{num}"

def apply_annotations(ax, fig, dates: list[date],
                       releases: list[tuple[str, date]],
                       mentions:  list[tuple[str, date]],
                       allowed: set | None = None):
    date_set = set(dates)
    x_nums   = {d: mdates.date2num(datetime.combine(d, datetime.min.time())) for d in dates}
    x_start  = min(x_nums.values())
    x_end    = max(x_nums.values())
    y_bot    = ax.get_ylim()[0]

    markers = []
    for alias, d in releases:
        if d in date_set and (allowed is None or alias in allowed):
            markers.append((d, alias, 'release'))
    for alias, d in mentions:
        if d in date_set and (allowed is None or alias in allowed):
            markers.append((d, alias, 'mention'))

    if not markers:
        return

    groups = defaultdict(list)
    for d, alias, typ in markers:
        groups[d].append((alias, typ))

    tick_colors = {}

    DX_DATA = 0.3
    DX_PT = 5

    for d, items in groups.items():
        n = len(items)
        rx_center = x_nums[d]
        for i, (alias, typ) in enumerate(items):
            offset_data = (i - (n-1)/2) * DX_DATA
            rx = rx_center + offset_data
            color = REP_COLORS.get(alias, BLUE)
            prefix = "R" if typ == 'release' else "M"
            label = _alias_to_short(alias, prefix)
            marker = "v" if typ == 'release' else "*"
            ax.plot(rx, y_bot, marker, color=color,
                    markersize=5, clip_on=False, zorder=6)
            offset_pt = (i - (n-1)/2) * DX_PT
            y_offset = -13 if typ == 'release' else -19
            ax.annotate(
                label, xy=(rx, y_bot), xycoords="data",
                xytext=(offset_pt, y_offset), textcoords="offset points",
                fontsize=6, color=color, ha="center", va="top",
                fontweight="bold", annotation_clip=False,
            )

        if n == 1:
            tick_colors[d] = REP_COLORS.get(items[0][0], BLUE)

    if tick_colors:
        fig.canvas.draw()
        for lbl in ax.get_xticklabels():
            if not lbl.get_text():
                continue
            try:
                tick_date = mdates.num2date(lbl.get_position()[0]).date()
            except (ValueError, OverflowError):
                continue
            if tick_date in tick_colors:
                lbl.set_color(tick_colors[tick_date])
                lbl.set_fontweight("bold")
                lbl.set_fontsize(8)

# ── Single-line graph ──────────────────────────────────────────────────────
def gen_single(dates: list[date], counts: list[int],
               title: str, ylabel: str, out: Path,
               releases: list | None = None,
               mentions:  list | None = None,
               allowed_aliases: set | None = None,
               prev_month_sum: float | None = None,
               peak_alltime: float | None = None):
    y = np.array(counts, float)
    fig, ax = base_fig(height=3.8)
    x_num = setup_x_axis(ax, dates)
    setup_y_axis(ax, float(y.max()) if y.size else 0)
    ax.margins(x=0.02, y=0.05)

    xs, ys = smooth(x_num, y)
    ax.plot(xs, ys, color=LINE, linewidth=2.5, zorder=3)
    ax.fill_between(xs, ys, color=LINE, alpha=0.15, zorder=2)
    ax.scatter(x_num, y, color=BLUE, s=30, zorder=4, linewidths=0)

    style_ax(ax, title, ylabel)
    plt.tight_layout(pad=0.8)
    plt.subplots_adjust(bottom=0.18)

    add_stats_bar(fig, y, prev_month_sum=prev_month_sum, peak_alltime=peak_alltime)

    if releases or mentions:
        apply_annotations(ax, fig, dates,
                          releases or [], mentions or [],
                          allowed_aliases)
    save_svg(fig, out)

# ── Multi-line graph ───────────────────────────────────────────────────────
def gen_multi(dates: list[date], series: dict[str, list[int]],
              title: str, ylabel: str, out: Path,
              show_total: bool = False,
              releases: list | None = None,
              mentions:  list | None = None,
              allowed_aliases: set | None = None,
              prev_month_sum: float | None = None,
              peak_alltime: float | None = None):
    fig, ax = base_fig(height=4.3)
    x_num = setup_x_axis(ax, dates)
    ax.margins(x=0.02, y=0.05)

    all_y: list[float] = []
    total = np.zeros(len(dates))

    for alias, counts in series.items():
        y = np.array(counts, float)
        total += y
        all_y.extend(counts)
        color = REP_COLORS.get(alias, BLUE)
        xs, ys = smooth(x_num, y)
        ax.plot(xs, ys, color=color, linewidth=2.0, zorder=3, label=alias)
        ax.scatter(x_num, y, color=color, s=18, zorder=4, linewidths=0)

    if show_total and len(series) > 1:
        tc = REP_COLORS["Total"]
        xs, ys = smooth(x_num, total)
        ax.plot(xs, ys, color=tc, linewidth=2.5, linestyle="--", zorder=3, label="Total")
        ax.scatter(x_num, total, color=tc, s=22, zorder=4, linewidths=0, marker="D")
        all_y.extend(total.tolist())

    avg_val = float(np.mean(total[:-1])) if len(total) > 1 else float(np.mean(total))
    ax.axhline(avg_val, color=AVG_COLOR, linewidth=1.5, linestyle=":", zorder=2, label="Average")

    setup_y_axis(ax, max(all_y) if all_y else 0)

    handles, labels = ax.get_legend_handles_labels()
    extra_cols = (1 if show_total and len(series) > 1 else 0) + 1
    leg = ax.legend(handles, labels, fontsize=7, framealpha=0,
                    loc="upper left",
                    ncol=len(series) + extra_cols)
    all_aliases = (list(series.keys())
                   + (["Total"] if show_total and len(series) > 1 else [])
                   + ["Average"])
    for text, alias in zip(leg.get_texts(), all_aliases):
        text.set_color(REP_COLORS.get(alias, BLUE))

    style_ax(ax, title, ylabel)
    ax.set_xlabel("Last Month", color=BLUE, fontsize=8,
                  fontfamily="DejaVu Sans", fontweight="bold",
                  labelpad=20)
    plt.tight_layout(pad=0.8)
    plt.subplots_adjust(bottom=0.28)

    add_stats_bar(fig, total, y_pos=0.10, prev_month_sum=prev_month_sum, peak_alltime=peak_alltime)

    if releases or mentions:
        apply_annotations(ax, fig, dates,
                          releases or [], mentions or [],
                          allowed_aliases)
    save_svg(fig, out)

# ── Contribution graph footer ──────────────────────────────────────────────
def add_contribution_footer(svg_path: Path, stats_text: str):
    if not svg_path.exists():
        print(f"[WARN] {svg_path} not found, skipping footer", file=sys.stderr)
        return

    content = svg_path.read_text(encoding="utf-8")
    content = re.sub(
        r'<!-- stats-footer -->.*?<!-- /stats-footer -->',
        '', content, flags=re.DOTALL
    )

    m_w = re.search(r'(<svg[^>]+width=["\'])([0-9.]+)(["\'])', content)
    m_h = re.search(r'(<svg[^>]+height=["\'])([0-9.]+)(["\'])', content)
    if not m_w or not m_h:
        print("[WARN] contribution SVG: cannot parse width/height, skipping footer",
              file=sys.stderr)
        return

    svg_w   = float(m_w.group(2))
    svg_h   = float(m_h.group(2))
    new_h   = svg_h + 120
    cx      = svg_w / 2

    content = content[:m_h.start()] + m_h.group(1) + str(new_h) + m_h.group(3) + content[m_h.end():]

    def _extend_vb(m):
        parts = m.group(2).split()
        if len(parts) == 4:
            parts[3] = str(float(parts[3]) + 120)
        return m.group(1) + " ".join(parts) + m.group(3)
    content = re.sub(r'(viewBox=["\'])([^"\']+)(["\'])', _extend_vb, content, count=1)

    last_month_y = svg_h + 35
    stats_y      = svg_h + 65

    footer = (
        f'\n<!-- stats-footer -->\n'
        f'<text x="{cx}" y="{last_month_y}" text-anchor="middle" '
        f'font-family="DejaVu Sans" font-size="11" font-weight="bold" '
        f'fill="{BLUE}">Last Month</text>\n'
        f'<text x="{cx}" y="{stats_y}" text-anchor="middle" '
        f'font-family="DejaVu Sans" font-size="8.5" font-weight="bold" '
        f'fill="{BLUE}">{stats_text}</text>\n'
        f'<!-- /stats-footer -->\n'
    )
    content = content.replace("</svg>", footer + "</svg>")
    svg_path.write_text(content, encoding="utf-8")
    print(f"[INFO] contribution footer written → height {svg_h} → {new_h}")

# ── Main ───────────────────────────────────────────────────────────────────
def main():
    h = load_history()
    h = take_snapshot(h)
    save_history(h)

    releases = load_releases()
    mentions  = load_mentions()
    dates     = date_range()
    name      = "Marcin Grygiel aka FirstEver"

    mention_aliases = {"Rep1", "Rep2"}

    # ── Followers
    prev_followers = sum(daily_delta(h, "followers", offset_days=DAYS))
    gen_single(dates, daily_delta(h, "followers"),
               f"{name} — Daily Follower Growth", "New Followers",
               ASSETS_DIR / "followers.svg",
               prev_month_sum=float(prev_followers),
               peak_alltime=alltime_peak(h, "followers"))

    # ── Stars (total)
    prev_stars = sum(daily_delta(h, "stars_total", offset_days=DAYS))
    gen_single(dates, daily_delta(h, "stars_total"),
               f"{name} — Daily Stars", "New Stars",
               ASSETS_DIR / "stars.svg",
               prev_month_sum=float(prev_stars),
               peak_alltime=alltime_peak(h, "stars_total"))

    # ── Profile views
    start = TODAY - timedelta(days=DAYS - 1)
    views = [
        h.get((start + timedelta(days=i)).isoformat(), {}).get("profile_views", 0)
        for i in range(DAYS)
    ]
    start_prev = TODAY - timedelta(days=DAYS * 2 - 1)
    prev_views_sum = float(sum(
        h.get((start_prev + timedelta(days=i)).isoformat(), {}).get("profile_views", 0)
        for i in range(DAYS)
    ))
    gen_single(dates, views,
               f"{name} — Profile Views", "Views / day",
               ASSETS_DIR / "profile-views.svg",
               prev_month_sum=prev_views_sum,
               peak_alltime=alltime_peak(h, "profile_views"))

    # ── GitHub Downloads
    gh_dl = {alias: daily_delta(h, "gh_downloads", alias) for alias in REPOS}
    prev_gh_total = float(sum(
        sum(daily_delta(h, "gh_downloads", alias, offset_days=DAYS))
        for alias in REPOS
    ))
    gen_multi(dates, gh_dl,
              f"{name} — GitHub Downloads / day", "Downloads / day",
              ASSETS_DIR / "github-downloads.svg",
              show_total=True,
              releases=releases,
              mentions=mentions,
              allowed_aliases=set(REPOS.keys()),
              prev_month_sum=prev_gh_total,
              peak_alltime=alltime_peak_multi(h, [("gh_downloads", alias) for alias in REPOS]))

    # ── PSGallery Downloads
    ps_dl = {alias: daily_delta(h, "ps_downloads", alias) for alias in PS_MODULES}
    prev_ps_total = float(sum(
        sum(daily_delta(h, "ps_downloads", alias, offset_days=DAYS))
        for alias in PS_MODULES
    ))
    gen_multi(dates, ps_dl,
              f"{name} — PSGallery Downloads / day", "Downloads / day",
              ASSETS_DIR / "psgallery-downloads.svg",
              show_total=True,
              releases=releases,
              mentions=mentions,
              allowed_aliases={"Rep1", "Rep2"},
              prev_month_sum=prev_ps_total,
              peak_alltime=alltime_peak_multi(h, [("ps_downloads", alias) for alias in PS_MODULES]))

    # ── Contribution graph footer
    views_arr = np.array(views, float)
    delta_str, avg7, avg31, _, _ = compute_stats(views_arr)
    contrib_stats = (
        f"▲ vs yesterday: {delta_str} / day"
        f"   │   ⌀ last 7 days: {avg7} / day"
        f"   │   ⌀ last 31 days: {avg31} / day"
    )
    add_contribution_footer(ASSETS_DIR / "contribution-graph.svg", contrib_stats)

if __name__ == "__main__":
    main()
