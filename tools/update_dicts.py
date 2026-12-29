#!/usr/bin/env python3
"""下载/更新用户扩展词库到 ~/.local/share/pinyin-libime/dicts/。

词源:felixonmars/fcitx5-pinyin-zhwiki 的最新 release(月更):
  zhwiki(维基百科词条)、zhwiktionary(维基词典,成语/习语)、
  web-slang(网络流行语)。下载 .dict.yaml 后转换为引擎文本词库格式。
  说明:该源的二进制 .dict 是新版 libime 格式(zstd 压缩、版本 2),
  与 jammy 的 libime 1.0.11 运行库不兼容,故取文本版转换。

  许可:数据遵循维基媒体许可(CC-BY-SA),代码 Unlicense。

用法:
  uv run --no-project python tools/update_dicts.py            # 全部更新+转换
  uv run --no-project python tools/update_dicts.py --probe    # 更新后跑覆盖报告
  uv run --no-project python tools/update_dicts.py --source zhwiktionary

重启引擎进程后生效。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

DICT_DIR = Path.home() / ".local/share/pinyin-libime/dicts"

ZH_API = "https://api.github.com/repos/felixonmars/fcitx5-pinyin-zhwiki/releases/latest"
ZH_LICENSE = "数据遵循维基媒体许可(CC-BY-SA),代码 Unlicense"

SOURCES = {
    # 维基百科词条(专名/新词/常见词)
    "zhwiki": {"api": ZH_API, "pattern": "zhwiki-*.dict.yaml", "license": ZH_LICENSE},
    # 维基词典(词典性词条,成语/习语覆盖更好)
    "zhwiktionary": {"api": ZH_API, "pattern": "zhwiktionary-*.dict.yaml", "license": ZH_LICENSE},
    # 网络流行语
    "web-slang": {"api": ZH_API, "pattern": "web-slang-*.dict.yaml", "license": ZH_LICENSE},
}

# 覆盖探针:系统 sc.dict 缺失、但常规输入应当能出的词(部分含 zhwiki 特有条目)
PROBE = ["各司其职", "各抒己见", "熟视无睹", "亡羊补牢", "开卷有益", "患难与共",
         "水滴石穿", "百炼成钢", "举一反三", "实事求是", "循序渐进", "融会贯通",
         "开箱即用", "温故知新", "对症下药", "脚踏实地"]


def latest_asset_url(api: str, pattern: str) -> tuple[str, str, str]:
    """返回 (下载 url, 资产文件名, release tag)。资产名按 fnmatch 匹配。"""
    import fnmatch
    req = urllib.request.Request(api, headers={"Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        release = json.load(r)
    tag = release.get("tag_name", "?")
    for a in release.get("assets", []):
        name = a.get("name", "")
        if fnmatch.fnmatch(name, pattern):
            return a["browser_download_url"], name, tag
    raise SystemExit(f"{api} 最新 release({tag})没有匹配 {pattern}(assets="
                     f"{[a.get('name') for a in release.get('assets', [])]})")


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"下载 {url} → {dest}")
    with urllib.request.urlopen(url, timeout=180) as r, open(dest, "wb") as f:
        f.write(r.read())
    print(f"  完成:{dest.stat().st_size / 1e6:.1f} MB")


_REPO = Path(__file__).resolve().parents[1]
# 严格音节集:libime encodeFullPinyin 接受的音节(由 syllables.txt 实测裁剪,
# 剔除 hm/hng/len/lue/nue 等 DP 分词可用但编码器拒绝的音节)
SYLLABLES = {
    ln.strip().lower()
    for ln in (_REPO / "src/pinyin_libime/ime/data/syllables_strict.txt").read_text().splitlines()
    if ln.strip()
}


def _has_cjk(s: str) -> bool:
    return any("\u4e00" <= c <= "\u9fff" for c in s)


def _all_cjk(s: str) -> bool:
    return bool(s) and all("\u4e00" <= c <= "\u9fff" for c in s)


def yaml_to_text(src: Path, dest: Path, prob: float = 2.0) -> int:
    """rime .dict.yaml → 我们的文本词库。

    yaml 正文:词\t拼音音节(空格分隔,无声调)。转成「汉字 拼音'拼音 概率」。
    过滤(一行坏词会让 libime 整个词库加载失败,必须严格):
      - 词全为汉字(libime 文本词库不支持中英混排)
      - 音节小写后必须命中合法拼音音节表(syllables.txt,414 个)
    概率沿用官方标度 log10(频次/100):常用词约 2~4,0 等于最低优先级;
    yaml 无频次,统一给 prob 让词面能参与候选竞争。
    返回写入词条数。
    """
    count = 0
    with open(src, encoding="utf-8") as fin, open(dest, "w", encoding="utf-8") as fout:
        in_body = False
        for line in fin:
            line = line.rstrip("\n")
            if not in_body:
                if line == "...":
                    in_body = True
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            word, py = parts[0].strip(), parts[1].strip()
            syls = [t.lower() for t in py.split()]
            if not _all_cjk(word) or not syls:
                continue
            if not all(t in SYLLABLES for t in syls):
                continue
            py_join = "'".join(syls)
            fout.write(f"{word} {py_join} {prob}\n")
            count += 1
    return count


def probe_report() -> None:
    """覆盖报告:探针词面在词库文件中的命中(UTF-8 直查,含二进制词库)。"""
    files = sorted(p for p in DICT_DIR.glob("*") if p.is_file())
    print("词库目录:", [str(f) for f in files] or "空(先运行下载)")
    blobs = [f.read_bytes() for f in files]
    miss = []
    for w in PROBE:
        if any(w.encode("utf-8") in b for b in blobs):
            print(f"  ✓ {w}")
        else:
            miss.append(w)
    print(f"探针 {len(PROBE)} 词,词面缺失 {len(miss)}: {miss or '无'}")
    print("(词面命中≠出词排名;最终以重启引擎后真机打字为准)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", choices=sorted(SOURCES), action="append",
                    default=[], help="只更新指定源(默认全部)")
    ap.add_argument("--prob", type=float, default=2.0,
                    help="词条概率(log10(频次/100) 标度,常用词约 2~4;默认 2.0)")
    ap.add_argument("--probe", action="store_true", help="更新后跑覆盖报告")
    args = ap.parse_args()

    names = args.source or sorted(SOURCES)
    for name in names:
        src = SOURCES[name]
        url, asset, tag = latest_asset_url(src["api"], src["pattern"])
        raw = DICT_DIR / asset
        print(f"[{name}] {tag}  许可: {src['license']}")
        download(url, raw)
        txt = raw.with_suffix(".txt")
        n = yaml_to_text(raw, txt, prob=args.prob)
        raw.unlink()  # yaml 用完即删,引擎只加载 .txt
        print(f"  转换:{n} 词条 → {txt.name}({txt.stat().st_size / 1e6:.1f} MB)")
    if args.probe:
        probe_report()


if __name__ == "__main__":
    main()
