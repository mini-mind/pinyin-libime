"""把 pinyin-libime 的扩展词库导出为 Rime(fcitx5-rime)词典。

本机 pinyin-libime 相对 Ubuntu 自带 rime(朙月拼音 luna_pinyin_simp)的主要优势是
词库覆盖:维基百科/维基词典/网络流行语补进了 170 万词条(2026 技术词如 大模型/
智能体/向量数据库 在 rime 自带 luna 里都没有)。该脚本把这批扩展词导出成 Rime
`.dict.yaml`,经 `import_tables` 合并进 luna_pinyin 方案即可复用。

权重标定(实测 rime 1.7.3,librime C API 直接驱动 luna_pinyin_simp):
  - rime 自带 luna 表权重是语料频次:常用词上万(北京 54109),低频词几百
    (微雕 526, 推送 783)。
  - **必须只导出 rime 原表没有的 (词,拼音)**:同名条目会覆盖 luna 原权重,
    全量导入会把 你好(21493)/推送(783) 等打乱,实测 `tuisong` 变成 推颂 第一。
  - 分档权重:prob≥3(手工精选 extra.dict)→ 50000;prob≥2.5(维基词典/zhwiki)
    → 500(低于 luna 低频词但不低于句组合,微调可进前二而不抢 推送);其余 → 100。
    实测 500 档下 推送 仍第一(推颂排第二、合理),大模型/智能体/向量数据库/
    上下文 升首选;1000 档会让 推颂 抢走 推送 第一,不可取。
  - 如需更强覆盖可 --weight 统一覆盖或 --weight-map 调整。

用法:
  uv run --no-project python tools/export_rime_dict.py \\
      --out ~/.local/share/fcitx5/rime/pinyin_libime.dict.yaml

  # 安装到 fcitx5-rime 用户目录(自动生成合并词典+方案补丁,不覆盖已有配置):
  uv run --no-project python tools/export_rime_dict.py --install
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_DICTS_DIR = Path.home() / ".local/share/pinyin-libime/dicts"
DEFAULT_EXTRA = Path.home() / ".local/share/pinyin-libime/extra.dict"
SYLLABLES = REPO / "src/pinyin_libime/ime/data/syllables_strict.txt"
DEFAULT_RIME_USER_DIR = Path.home() / ".local/share/fcitx5/rime"


def load_syllables() -> set[str]:
    if SYLLABLES.exists():
        return {ln.strip() for ln in SYLLABLES.read_text(encoding="utf-8").splitlines()
                if ln.strip()}
    return set()


def parse_entry(line: str) -> tuple[str, list[str], float] | None:
    """我们的文本词库行:『汉字 拼音'拼音 [概率]』→ (词, 音节, 概率)。"""
    parts = line.strip().split()
    if len(parts) < 2:
        return None
    word, py = parts[0], parts[1]
    try:
        prob = float(parts[2]) if len(parts) >= 3 else 2.0
    except ValueError:
        prob = 2.0
    syls = [s for s in py.split("'") if s]
    if not syls:
        return None
    return word, syls, prob


def collect(sources: list[Path], syllables: set[str]) -> dict[tuple[str, str], float]:
    """读取全部源文件,按 (词, 拼音) 去重取最大概率;过滤非严格音节。"""
    entries: dict[tuple[str, str], float] = {}
    for src in sources:
        if not src.exists():
            continue
        for line in src.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            parsed = parse_entry(line)
            if not parsed:
                continue
            word, syls, prob = parsed
            if syllables and any(s not in syllables for s in syls):
                continue
            key = (word, " ".join(syls))
            if prob > entries.get(key, -1.0):
                entries[key] = prob
    return entries


def load_rime_existing(table: Path | None) -> set[tuple[str, str]]:
    """读取 rime 已编译表里已有的 (词, 拼音),增量导出让位给原表权重。"""
    existing: set[tuple[str, str]] = set()
    if not table or not table.exists():
        return existing
    for ln in table.read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split("\t")
        if len(parts) >= 3:
            existing.add((parts[0], parts[1]))
    return existing


DEFAULT_RIME_TABLE = Path("/usr/share/rime-data/build/luna_pinyin.table.txt")


def tier_weight(prob: float) -> int:
    if prob >= 3:
        return 50000
    if prob >= 2.5:
        return 500
    return 100


def write_rime_dict(entries: dict[tuple[str, str], float], out: Path, name: str,
                    existing: set[tuple[str, str]] | None = None,
                    weight: int | None = None) -> int:
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"name: {name}",
        'version: "1.0"',
        "sort: by_weight",
        "use_preset_vocabulary: false",
        "...",
        "",
    ]
    existing = existing or set()
    n = 0
    for (word, pinyin), prob in entries.items():
        if len(word) < 2:  # 单字交给 rime 自带字表
            continue
        if (word, pinyin) in existing:  # 增量:不覆盖 rime 原词权重
            continue
        w = weight if weight is not None else tier_weight(prob)
        lines.append(f"{word}\t{pinyin}\t{w}")
        n += 1
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return n


def default_sources() -> list[Path]:
    srcs: list[Path] = []
    if DEFAULT_EXTRA.exists():
        srcs.append(DEFAULT_EXTRA)
    if DEFAULT_DICTS_DIR.is_dir():
        srcs += sorted(p for p in DEFAULT_DICTS_DIR.glob("*.txt") if not p.name.startswith("."))
    return srcs


def install(out_dir: Path, entries: dict[tuple[str, str], float], name: str = "pinyin_libime",
            existing: set[tuple[str, str]] | None = None, weight: int | None = None) -> None:
    """在 fcitx5-rime 用户目录落 3 个文件(幂等,不覆盖已有 custom patch)。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    dict_path = out_dir / f"{name}.dict.yaml"
    n = write_rime_dict(entries, dict_path, name, existing=existing, weight=weight)
    merged = out_dir / f"luna_pinyin.{name}.dict.yaml"
    merged.write_text(
        "---\n"
        f"name: luna_pinyin.{name}\n"
        'version: "1.0"\n'
        "sort: by_weight\n"
        "use_preset_vocabulary: true\n"
        "import_tables:\n"
        "  - luna_pinyin\n"
        f"  - {name}\n"
        "...\n",
        encoding="utf-8",
    )
    patch = out_dir / "luna_pinyin_simp.custom.yaml"
    desired = f"patch:\n  translator/dictionary: luna_pinyin.{name}\n"
    if patch.exists():
        cur = patch.read_text(encoding="utf-8", errors="replace")
        if f"luna_pinyin.{name}" in cur:
            print(f"已存在补丁 {patch},跳过")
        else:
            bak = patch.with_suffix(".custom.yaml.bak")
            bak.write_text(cur, encoding="utf-8")
            patch.write_text(cur.rstrip() + "\n" + desired, encoding="utf-8")
            print(f"已追加补丁到 {patch}(原文件备份为 {bak})")
    else:
        patch.write_text(desired, encoding="utf-8")
        print(f"已写方案补丁 {patch}")
    print(f"已写词典 {dict_path} 与合并词典 {merged}")
    print(f"条目数(增量): {n}")
    print("下一步:重启 fcitx5-rime(或执行 rime_deployer --build "
          f"{out_dir} /usr/share/rime-data {out_dir}/build)后选 luna_pinyin_simp")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="导出 pinyin-libime 扩展词库为 Rime dict.yaml")
    ap.add_argument("--source", action="append", default=[], help="源文本词库(可多次;默认本机 dicts/*.txt + extra.dict)")
    ap.add_argument("--out", type=Path, default=None, help="输出 dict.yaml 路径")
    ap.add_argument("--name", default="pinyin_libime", help="Rime 词典 name(默认 pinyin_libime)")
    ap.add_argument("--install", action="store_true", help="直接安装到 fcitx5-rime 用户目录(~/.local/share/fcitx5/rime)")
    ap.add_argument("--rime-user-dir", type=Path, default=DEFAULT_RIME_USER_DIR, help="fcitx5-rime 用户目录")
    ap.add_argument("--no-syllable-filter", action="store_true", help="不按严格音节表过滤")
    ap.add_argument("--rime-table", type=Path, default=DEFAULT_RIME_TABLE,
                    help="rime 已编译表(默认 luna_pinyin.table.txt),导出时跳过已有词")
    ap.add_argument("--all", action="store_true", help="不跳过 rime 已有词(全量导出,会覆盖原权重,慎用)")
    ap.add_argument("--weight", type=int, default=None,
                    help="统一覆盖权重(默认按概率分档:3+→50000, 2.5→500, 其余→100)")
    args = ap.parse_args(argv)

    sources = [Path(s) for s in args.source] if args.source else default_sources()
    if not sources:
        print("没有找到源词库(先运行 tools/update_dicts.py 或检查参数)", file=sys.stderr)
        return 1
    syllables = set() if args.no_syllable_filter else load_syllables()
    entries = collect(sources, syllables)
    if not entries:
        print("源词库没有可导出的条目", file=sys.stderr)
        return 1

    existing = set() if args.all else load_rime_existing(
        args.rime_table if args.rime_table and args.rime_table.exists()
        else (DEFAULT_RIME_TABLE if DEFAULT_RIME_TABLE.exists() else None))
    if args.install:
        install(args.rime_user_dir, entries, name=args.name,
                existing=existing, weight=args.weight)
        return 0

    out = args.out or Path.cwd() / f"{args.name}.dict.yaml"
    n = write_rime_dict(entries, out, args.name, existing=existing, weight=args.weight)
    print(f"导出 {n} 条(增量,跳过 rime 已有 {len(existing)} 对)→ {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
