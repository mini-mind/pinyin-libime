"""Offline pinyin input engine for pinyin-libime (WP1: local dictionary).

Public API: :class:`PinyinEngine` -- thread-safe, lazy-loading converter from
tone-less pinyin strings to ranked hanzi candidates.  Dictionary tables live
in ``pinyin_libime/ime/data/`` and are built by ``tools/build_dict.py``.
"""

from .engine import PinyinEngine

__all__ = ["PinyinEngine"]
