"""Local group-scoped image decoding and cached vision descriptions.

V1/V2 format: 15-byte header, PKCS7 AES-ECB region, raw region, XOR tail.
Never download URLs from message XML or search another conversation's files.
"""
import hashlib
import io
import json
import re
import struct
import warnings
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from PIL import Image


MAX_BYTES = 12 * 1024 * 1024


class ImageUnavailable(RuntimeError):
    pass


def is_image(data):
    return (data.startswith((b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF8', b'wxgf'))
            or (data.startswith(b'RIFF') and data[8:12] == b'WEBP'))


def decode_dat(data, key=None, xor_key=None):
    if not data or len(data) > MAX_BYTES:
        raise ImageUnavailable('图片为空或超过大小限制')
    if is_image(data):
        return data
    if data[:6] in (b'\x07\x08V1\x08\x07', b'\x07\x08V2\x08\x07'):
        if data[:6] == b'\x07\x08V1\x08\x07':
            key = b'cfcd208495d565ef'
        if key is None or len(key) != 16 or len(data) < 31:
            raise ImageUnavailable('本机图片解密密钥尚未就绪')
        aes_size, xor_size = struct.unpack_from('<II', data, 6)
        encrypted_size = (aes_size // 16 + 1) * 16
        end = 15 + encrypted_size
        if end > len(data) or xor_size > len(data) - end:
            raise ImageUnavailable('图片文件不完整')
        try:
            decoder = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
            padded = decoder.update(data[15:end]) + decoder.finalize()
            unpad = padding.PKCS7(128).unpadder()
            head = unpad.update(padded) + unpad.finalize()
        except ValueError:
            raise ImageUnavailable('图片解密校验失败') from None
        if len(head) != aes_size or not is_image(head):
            raise ImageUnavailable('图片密钥与当前文件不匹配')
        raw_end = len(data) - xor_size
        if xor_size and xor_key is None:
            if head.startswith(b'\xff\xd8\xff') and xor_size >= 2:
                candidate = data[-2] ^ 0xff
                if data[-1] ^ candidate == 0xd9:
                    xor_key = candidate
            if xor_key is None:
                raise ImageUnavailable('图片尾部解密密钥缺失')
        tail = bytes(value ^ xor_key for value in data[raw_end:]) if xor_size else b''
        return head + data[end:raw_end] + tail
    for magic in (b'\xff\xd8\xff', b'\x89PNG', b'GIF8', b'RIFF'):
        k = data[0] ^ magic[0]
        if bytes(b ^ k for b in data[:len(magic)]) == magic:
            return bytes(b ^ k for b in data)
    raise ImageUnavailable('无法识别本机图片格式')


def normalize_image(data):
    """Decode fully, strip metadata and bound the upload size/resolution."""
    if data.startswith(b'wxgf'):
        try:
            import av
            start = data.find(b'\x00\x00\x00\x01\x40\x01')
            if start < 0:
                raise ImageUnavailable('微信动态表情的视频数据不可用')
            first = last = None
            with av.open(io.BytesIO(data[start:]), format='hevc') as container:
                for index, frame in enumerate(container.decode(video=0)):
                    if frame.width * frame.height > 25_000_000:
                        raise ImageUnavailable('表情像素数超过限制')
                    if first is None:
                        first = frame
                    last = frame
                    if index >= 119:
                        break
            if first is None:
                raise ImageUnavailable('微信动态表情没有可读取的画面')
            frames = [first.to_image(), last.to_image()]
            for frame in frames:
                frame.thumbnail((800, 800))
            width = max(frame.width for frame in frames)
            height = max(frame.height for frame in frames)
            picture = Image.new('RGB', (width * 2, height), 'white')
            for index, frame in enumerate(frames):
                picture.paste(frame.convert('RGB'), (index * width, 0))
            output = io.BytesIO()
            picture.save(output, format='JPEG', quality=88)
            return output.getvalue(), 'image/jpeg'
        except ImageUnavailable:
            raise
        except Exception as exc:
            raise ImageUnavailable('微信动态表情暂时无法解码') from exc
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as im:
                if im.width * im.height > 25_000_000:
                    raise ImageUnavailable('图片像素数超过限制')
                count = getattr(im, 'n_frames', 1)
                if count > 1:
                    indices = (0, count - 1)
                    frames = []
                    for index in indices:
                        im.seek(index)
                        frame = im.convert('RGB')
                        frame.thumbnail((800, 800))
                        frames.append(frame)
                    width = max(frame.width for frame in frames)
                    height = max(frame.height for frame in frames)
                    picture = Image.new('RGB', (width * 2, height), 'white')
                    for index, frame in enumerate(frames):
                        picture.paste(frame, (index * width, 0))
                else:
                    im.load()
                    picture = im.convert('RGB')
                    picture.thumbnail((1600, 1600))
                output = io.BytesIO()
                picture.save(output, format='JPEG', quality=88)
                return output.getvalue(), 'image/jpeg'
    except (OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise ImageUnavailable('图片尚不完整或格式暂不支持') from None


class ImageContext:
    def __init__(self, root, state, ai, bot_id):
        self.root, self.state, self.ai, self.bot_id = Path(root), state, ai, bot_id
        state.execute('''CREATE TABLE IF NOT EXISTS image_memory(
            group_id TEXT, shard TEXT, local_id INTEGER, image_hash TEXT, summary TEXT,
            PRIMARY KEY(group_id,shard,local_id))''')
        state.commit()

    def cached(self, group_id, shard, local_id):
        row = self.state.execute('SELECT summary FROM image_memory WHERE group_id=? AND shard=? AND local_id=?',
                                 (group_id, shard, local_id)).fetchone()
        return row[0] if row else None

    def keys(self, account, sample):
        key_path = self.root / 'image_keys.json'
        if key_path.exists():
            cfg = json.loads(key_path.read_text())
            if cfg.get('account') == account.name:
                try:
                    key = cfg['aes_key'].encode('ascii')
                    decode_dat(sample, key, cfg.get('xor_key'))
                    return key, cfg.get('xor_key')
                except (ValueError, KeyError, ImageUnavailable):
                    pass
        # Linux client versions using kvcomm-derived account image keys.
        # Verify each candidate against this file; never assume derivation works.
        kvcomm = self.root / 'data/wechat/.xwechat/net/kvcomm'
        for path in kvcomm.glob('*.statistic'):
            for value in path.name.removeprefix('key_').split('_')[:2]:
                if not value.isdigit():
                    continue
                for wxid in (self.bot_id, account.name):
                    key = hashlib.md5((value + wxid).encode()).hexdigest()[:16].encode()
                    xor = int(value) & 255
                    try:
                        decode_dat(sample, key, xor)
                        return key, xor
                    except ImageUnavailable:
                        continue
        raise ImageUnavailable('当前账号的图片解密密钥尚未就绪')

    def paths(self, account, group_id, item):
        if not re.fullmatch(r'[0-9]+@chatroom', group_id):
            raise ImageUnavailable('无效图片会话')
        if (item.get('local_type', 3) & 0xffffffff) == 47:
            digest = item.get('sticker_md5', '')
            if not re.fullmatch(r'[0-9a-f]{32}', digest):
                raise ImageUnavailable('表情标识不可用')
            for path in (account / 'cache').glob('*/Emoticon/**/' + digest):
                if path.is_file() and path.resolve().is_relative_to(account.resolve()):
                    yield path
            return
        packed = item.get('packed_info_data') or b''
        if isinstance(packed, str):
            packed = packed.encode()
        hashes = list(dict.fromkeys(m.decode() for m in re.findall(rb'[0-9a-f]{32}', packed)))
        group_hash = hashlib.md5(group_id.encode()).hexdigest()
        month = datetime.fromtimestamp(item['create_time']).strftime('%Y-%m')
        folder = account / 'msg/attach' / group_hash / month / 'Img'
        bubble = account / 'cache' / month / 'Message' / group_hash / 'Bubble'
        for file_hash in hashes:
            for path in (folder / (file_hash + '.dat'), folder / (file_hash + '_h.dat'),
                         bubble / (file_hash + '_b.dat'), folder / (file_hash + '_t.dat')):
                if path.is_file() and path.resolve().is_relative_to(account.resolve()):
                    yield path

    def decode_sticker(self, data, item, account):
        if not data or len(data) > MAX_BYTES:
            raise ImageUnavailable('表情文件为空或过大')
        if is_image(data):
            return data
        if len(data) % 16:
            raise ImageUnavailable('表情文件为空、过大或不完整')
        def decrypt(key):
            dec = Cipher(algorithms.AES(key), modes.CBC(key)).decryptor()
            raw = dec.update(data) + dec.finalize()
            if not is_image(raw):
                return None
            unpad = padding.PKCS7(128).unpadder()
            try:
                result = unpad.update(raw) + unpad.finalize()
            except ValueError:
                return None
            return result if is_image(result) else None
        cached = getattr(self, '_sticker_key', None)
        if cached and cached[0] == account.name:
            result = decrypt(cached[1])
            if result is not None:
                return result
        kvcomm = self.root / 'data/wechat/.xwechat/net/kvcomm'
        seeds = set()
        for path in kvcomm.glob('*'):
            seeds.update(re.findall(r'(?<![0-9])[0-9]{4,12}(?![0-9])', path.name))
            try:
                if path.is_file() and path.stat().st_size < 1_000_000:
                    seeds.update(value.decode('ascii') for value in re.findall(
                        rb'(?<![0-9])[0-9]{4,12}(?![0-9])', path.read_bytes()))
            except OSError:
                continue
        ids = {self.bot_id, account.name, re.sub(r'_[0-9a-fA-F]{4}$', '', account.name)}
        for seed in sorted(seeds)[:5000]:
            for wxid in sorted(ids):
                key = hashlib.md5((seed + wxid + 'EMOTICON').encode()).digest()
                result = decrypt(key)
                if result is not None:
                    self._sticker_key = (account.name, key)
                    return result
        raise ImageUnavailable('当前账号的表情解密密钥尚未就绪')

    def describe(self, account, group_id, shard, item):
        sticker = (item.get('local_type', 3) & 0xffffffff) == 47
        cached = None if sticker else self.cached(group_id, shard, item['local_id'])
        if cached:
            return cached
        last_error = ImageUnavailable('这张图片还没有下载到本机')
        for path in self.paths(account, group_id, item):
            try:
                with path.open('rb') as f:
                    data = f.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ImageUnavailable('图片超过大小限制')
                key, xor = self.keys(account, data) if data[:6] == b'\x07\x08V2\x08\x07' else (None, None)
                decoded = self.decode_sticker(data, item, account) if (item.get('local_type', 3) & 0xffffffff) == 47 else decode_dat(data, key, xor)
                image, mime = normalize_image(decoded)
            except (ImageUnavailable, OSError) as exc:
                last_error = exc
                continue
            if sticker and decoded.startswith((b'GIF8', b'wxgf')):
                summary, _ = self.ai.describe_image(image, mime, sticker_frames=True)
            else:
                summary, _ = self.ai.describe_image(image, mime)
            if path.stem.endswith('_t'):
                summary = '（依据缩略图，细节可能不清晰）' + summary
            with self.state:
                self.state.execute('INSERT OR REPLACE INTO image_memory VALUES(?,?,?,?,?)',
                    (group_id, shard, item['local_id'], ('sticker-v2:' if sticker else '') + hashlib.sha256(image).hexdigest(), summary))
            return summary
        if isinstance(last_error, ImageUnavailable):
            raise last_error
        raise ImageUnavailable('本机图片暂时无法读取') from None
