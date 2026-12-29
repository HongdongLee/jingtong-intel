"""加密存档：私库的独立分支里只放密封文件，明文从不进 Git。

文件格式：b"JTG1" + 12 字节 nonce + gzip(JSON) 的 AES-GCM 密文（含 16 字节 tag）。
AAD 固定为 jingtong-intel/v1，防止把别的项目的密文混进来。
"""
from __future__ import annotations

import base64
import binascii
import gzip
import json
import os
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import secrets

MAGIC = b"JTG1"
NONCE_LEN = 12
AAD = b"jingtong-intel/v1"
KEY_ENV = "JTG_ARCHIVE_KEY"


class ArchiveKeyError(RuntimeError):
    """密钥缺失或格式不对。这种情况必须让整轮失败，不能降级成明文。"""


class ArchiveFormatError(RuntimeError):
    """文件不是本项目的密封格式，或已损坏。"""


def key_from_env(name: str = KEY_ENV) -> bytes:
    raw = os.environ.get(name, "").strip()
    if not raw:
        raise ArchiveKeyError(
            f"缺少环境变量 {name}：需要 32 字节 base64 密钥（openssl rand -base64 32）。"
        )
    try:
        key = base64.b64decode(raw.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError) as exc:
        raise ArchiveKeyError(f"{name} 不是合法 base64：{exc}") from exc
    if len(key) != 32:
        raise ArchiveKeyError(f"{name} 解出来是 {len(key)} 字节，AES-256 需要 32 字节。")
    return key


def generate_key_b64() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode("ascii")


def seal_json(payload: Any, key: bytes) -> bytes:
    plain = gzip.compress(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        compresslevel=9,
    )
    nonce = secrets.token_bytes(NONCE_LEN)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, plain, AAD)


def open_json(blob: bytes, key: bytes) -> Any:
    if not blob.startswith(MAGIC):
        raise ArchiveFormatError("不是 JTG1 密封文件")
    nonce = blob[len(MAGIC) : len(MAGIC) + NONCE_LEN]
    if len(nonce) != NONCE_LEN:
        raise ArchiveFormatError("nonce 被截断")
    try:
        plain = AESGCM(key).decrypt(nonce, blob[len(MAGIC) + NONCE_LEN :], AAD)
    except Exception as exc:  # InvalidTag 等
        raise ArchiveFormatError("解封失败：密钥不对或文件损坏") from exc
    return json.loads(gzip.decompress(plain).decode("utf-8"))


def seal_file(path: Path, payload: Any, key: bytes) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = seal_json(payload, key)
    path.write_bytes(blob)
    return len(blob)


def open_file(path: Path, key: bytes) -> Any:
    return open_json(path.read_bytes(), key)


def refuse_symlinks(root: Path) -> None:
    """归档分支里出现软链接一律拒绝，避免把本机文件带进云端或反向带出。"""
    for p in root.rglob("*"):
        if p.is_symlink():
            raise ArchiveFormatError(f"归档树出现符号链接：{p}")
