"""Select a native WeChat quote only after matching the message and preview."""
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import time
import unicodedata
from collections import Counter
from pathlib import Path

from PIL import Image, ImageEnhance
from Xlib import error


def source_row(group_id, guard):
    import sys
    sys.path.insert(0, '/bot')
    from bot import snapshot, table_for

    with snapshot(guard['shard']) as c:
        anchor = c.execute('SELECT m.*,n.user_name AS sender FROM ' + table_for(group_id) +
                           ' m LEFT JOIN Name2Id n ON n.rowid=m.real_sender_id WHERE m.local_id=?',
                           (int(guard['local_id']),)).fetchone()
    if not anchor:
        raise RuntimeError('Quote source unavailable during final check')
    return dict(anchor)


def covered_by_newer_text(group_id, guard):
    anchor = source_row(group_id, guard)
    from bot import newer_quote_text
    return newer_quote_text(group_id, anchor, guard['shard'])


def verify_source(group_id, source):
    anchor = source_row(group_id, source)
    from bot import quote_matches
    matches = quote_matches(group_id, anchor, source['shard'])
    original = matches.pop(anchor['server_id'], None)
    if (str(anchor['server_id']) != source['server_id'] or original != {anchor['sender']}
            or sorted(str(identity) for identity in matches) != source['matching_ids']
            or any(not all(senders) or anchor['sender'] in senders for senders in matches.values())):
        raise RuntimeError('Quote source changed before submission')


def canonical(text):
    return ''.join(ch for ch in unicodedata.normalize('NFKC', text)
                   if not ch.isspace() and unicodedata.category(ch) != 'Cf')


def _image(window):
    geometry = window.get_geometry()
    data = window.get_image(0, 0, geometry.width, geometry.height, 2, 0xffffffff)
    return Image.frombytes('RGB', (geometry.width, geometry.height), data.data, 'raw', 'BGRX')


def _separator(image, scale, expected):
    found = []
    for y in range(380 * scale, min(image.height - 45 * scale, 650 * scale)):
        samples = [image.getpixel((x * scale, y)) for x in range(290, 960, 5)]
        color, count = Counter(samples).most_common(1)[0]
        if count >= len(samples) * .8 and max(color) - min(color) < 5 and 170 <= color[0] <= 225:
            found.append(y)
    if not found:
        raise RuntimeError('Quote editor divider not found')
    chosen = min(found, key=lambda y: abs(y - expected))
    if abs(chosen - expected) > 20 * scale:
        raise RuntimeError('Quote editor layout is unsupported')
    return chosen


def _card(image, scale, divider):
    # The quote preview is a neutral grey rectangle in the otherwise empty editor.
    x = 295 * scale
    start, spans = None, []
    for y in range(divider + 45 * scale, min(image.height - 35 * scale, divider + 170 * scale)):
        pixel = image.getpixel((x, y)); bg = image.getpixel((700 * scale, y))
        match = max(pixel) - min(pixel) < 6 and 170 <= pixel[0] <= 235 and bg[0] - pixel[0] >= 5
        if match and start is None:
            start = y
        elif not match and start is not None:
            if y - start >= 15 * scale:
                spans.append((start, y))
            start = None
    if len(spans) != 1:
        return None
    top, bottom = spans[0]
    probe_y = top + 3 * scale
    color = image.getpixel((x, probe_y))
    end = x
    for xx in range(x, min(image.width - 30 * scale, 780 * scale)):
        pixel = image.getpixel((xx, probe_y))
        if sum(abs(pixel[i] - color[i]) for i in range(3)) > 20:
            end = xx
            break
    if end - x < 35 * scale:
        return None
    return end + 13 * scale, (top + bottom) // 2


def _ocr(image, mode='6'):
    buffer = io.BytesIO()
    ImageEnhance.Contrast(image.convert('L')).enhance(3).save(buffer, format='PNG')
    env = dict(os.environ, OMP_THREAD_LIMIT='1', OMP_NUM_THREADS='1')
    result = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'chi_sim+chi_tra+eng',
                             '--psm', mode, 'tsv'], input=buffer.getvalue(),
                            capture_output=True, timeout=8, env=env)
    if result.returncode:
        raise RuntimeError('Quote OCR unavailable')
    rows = csv.DictReader(io.StringIO(result.stdout.decode('utf-8', errors='replace')),
                          delimiter='\t', quoting=csv.QUOTE_NONE)
    return [(row['text'].strip(), int(row['left']), int(row['top']),
             int(row['width']), int(row['height'])) for row in rows
            if row.get('text', '').strip() and row.get('level') == '5']


def popup_near_point(x, y, width, height, point, scale):
    tolerance = 20 * scale
    return (min(abs(point[0] - x), abs(point[0] - x - width)) <= tolerance
            and y - tolerance <= point[1] <= y + height + tolerance)


def menu_options(rows, origin_x, origin_y):
    lines = []
    for word in sorted(rows, key=lambda row: row[2] + row[4] / 2):
        _, _, y, _, height = word
        if lines and abs(y + height / 2 - lines[-1][0]) <= max(3, height / 2):
            lines[-1][1].append(word)
        else:
            lines.append((y + height / 2, [word]))
    labels = {'复制': 'copy', '複製': 'copy', 'copy': 'copy', '引用': 'quote', 'quote': 'quote'}
    options = {}
    for center, words in lines:
        words.sort(key=lambda row: row[1])
        label = canonical(''.join(word[0] for word in words)).casefold()
        option = labels.get(label)
        if option:
            if option in options:
                raise RuntimeError('Quote menu is ambiguous')
            left = words[0][1]
            right = max(word[1] + word[3] for word in words)
            options[option] = (origin_x + (left + right) // 2, origin_y + int(center))
    if set(options) != {'copy', 'quote'}:
        raise RuntimeError('Quote menu options could not be verified')
    return options


def _menu(display, window, scale, xdo, point):
    root = display.screen().root
    before = set()
    for child in root.query_tree().children:
        try:
            if child.get_attributes().map_state == 2:
                before.add(child.id)
        except error.XError:
            pass
    origin = root.translate_coords(window.id, 0, 0)
    absolute_point = (origin.x + point[0], origin.y + point[1])
    xdo('mousemove', '--window', window.id, point[0], point[1], 'click', '3')
    deadline = time.monotonic() + 2
    popup = None
    while time.monotonic() < deadline:
        found = []
        for child in root.query_tree().children:
            try:
                g = child.get_geometry()
                if (child.id not in before and child.get_attributes().map_state == 2
                        and 'wechat' in str(child.get_wm_class()).lower()
                        and 75 * scale <= g.width <= 180 * scale
                        and 100 * scale <= g.height <= 400 * scale
                        and popup_near_point(g.x, g.y, g.width, g.height, absolute_point, scale)):
                    found.append(child)
            except error.XError:
                pass
        if len(found) == 1:
            popup = found[0]
            break
        time.sleep(.1)
    if popup is None:
        xdo('key', '--clearmodifiers', 'Escape')
        raise RuntimeError('Quote message menu could not be identified')
    g = popup.get_geometry()
    try:
        return popup, menu_options(_ocr(_image(popup), '11'), g.x, g.y)
    except Exception:
        xdo('key', '--clearmodifiers', 'Escape')
        raise


def _bubbles(window, scale, divider):
    image = _image(window)
    start, spans = None, []
    for y in range(70 * scale, divider - 5 * scale):
        white = any(min(image.getpixel((x * scale, y))) >= 248 for x in (330, 345, 360))
        if white and start is None:
            start = y
        elif not white and start is not None:
            if y - start >= 18 * scale and start > 71 * scale:
                spans.append((start, y))
            start = None
    points = []
    for start, end in reversed(spans[-15:]):
        middle = (start + end) // 2
        for x in (345, 330, 360):
            if min(image.getpixel((x * scale, middle))) >= 248:
                points.append((x * scale, middle))
                break
    return points


def sender_preview_matches(observed, names):
    header, sep, _ = canonical(observed).partition(':')
    return bool(sep and header.casefold() in {canonical(name).casefold() for name in names})


def _preview_matches(image, scale, divider, names):
    top = divider + 45 * scale
    bottom = min(image.height - 35 * scale, divider + 170 * scale)
    if bottom <= top:
        return False
    rows = _ocr(image.crop((280 * scale, top, min(image.width, 800 * scale), bottom)))
    return sender_preview_matches(''.join(row[0] for row in rows), names)


def _bubble_signature(window, scale, point):
    x, y = point
    crop = _image(window).crop((x - 15 * scale, y - 8 * scale, x + 135 * scale, y + 8 * scale))
    return hashlib.sha256(crop.tobytes()).digest()


class QuoteSession:
    def __init__(self, display, window, template, verify, xdo, scale, divider):
        self.display, self.window, self.template = display, window, template
        self.verify, self.xdo, self.scale, self.divider = verify, xdo, scale, divider
        self.selected = False

    def card(self):
        return _card(_image(self.window), self.scale, self.divider)

    def cancel(self):
        if not self.selected:
            return
        card = self.card()
        if card is None:
            raise RuntimeError('Quote preview cannot be safely cleared')
        self.verify(self.display, self.window, self.template)
        self.xdo('mousemove', '--window', self.window.id, card[0], card[1], 'click', '1')
        time.sleep(.2)
        if self.card() is not None:
            raise RuntimeError('Quote preview could not be cleared')
        self.selected = False

    def verify_selection(self):
        self.verify(self.display, self.window, self.template)
        if self.card() is None:
            raise RuntimeError('Quote preview disappeared before submission')

    def submitted(self):
        deadline = time.monotonic() + 2
        while self.card() is not None:
            if time.monotonic() >= deadline:
                raise RuntimeError('Quote preview remained after submission')
            time.sleep(.1)
        self.selected = False


def lock_uncertain():
    lock = Path('/bot/routing-safety-lock.json')
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as out:
            json.dump({'kind': 'quote_preview_uncertain'}, out)
    except FileExistsError:
        pass


def prepare(display, window, template, verify, xdo, target, sender_names, require_sender_preview=True):
    if (not isinstance(target, str) or not canonical(target) or not isinstance(sender_names, list)
            or (require_sender_preview and not sender_names)):
        raise ValueError('Quote target identity is incomplete')
    scale = 1 if window.get_geometry().width == 980 else 2
    verify(display, window, template)
    original = _separator(_image(window), scale, 557 * scale)
    session = QuoteSession(display, window, template, verify, xdo, scale, original)
    try:
        if session.card() is not None:
            raise RuntimeError('A quote draft already exists')
        deadline = time.monotonic() + 35
        for page in range(3):
            divider = _separator(_image(window), scale, original)
            for point in _bubbles(window, scale, divider):
                if time.monotonic() >= deadline:
                    raise RuntimeError('Quote target search timed out')
                verify(display, window, template)
                signature = _bubble_signature(window, scale, point)
                keeper = subprocess.Popen(['xclip', '-selection', 'clipboard', '-in', '-quiet'],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    keeper.stdin.write(b'__WEIXIN_QUOTE_SENTINEL__')
                    keeper.stdin.close()
                    time.sleep(.1)
                    popup, options = _menu(display, window, scale, xdo, point)
                    verify(display, window, template)
                    if popup.get_attributes().map_state != 2:
                        raise RuntimeError('Quote menu changed')
                    xdo('mousemove', *options['copy'], 'click', '1')
                    time.sleep(.15)
                    copied = subprocess.check_output(['xclip', '-selection', 'clipboard', '-o'], timeout=3).decode('utf-8')
                except (UnicodeError, subprocess.SubprocessError, RuntimeError):
                    xdo('key', '--clearmodifiers', 'Escape')
                    continue
                finally:
                    if keeper.poll() is None:
                        keeper.terminate(); keeper.wait(timeout=3)
                if canonical(copied) != canonical(target) or _bubble_signature(window, scale, point) != signature:
                    continue
                verify(display, window, template)
                popup, options = _menu(display, window, scale, xdo, point)
                verify(display, window, template)
                if popup.get_attributes().map_state != 2:
                    raise RuntimeError('Quote menu changed')
                xdo('mousemove', *options['quote'], 'click', '1')
                session.selected = True
                time.sleep(.25)
                image = _image(window)
                if _card(image, scale, original) is None:
                    raise RuntimeError('Quote preview could not be located')
                if require_sender_preview and not _preview_matches(image, scale, original, sender_names):
                    session.cancel()
                    continue
                verify(display, window, template)
                return session
            if page < 2:
                xdo('mousemove', '--window', window.id, 600 * scale, divider - 25 * scale,
                    'click', '--repeat', '5', '--delay', '60', '4')
                time.sleep(.2)
        raise RuntimeError('Quote target is not visible')
    except Exception:
        try:
            session.cancel()
        except Exception:
            lock_uncertain()
        raise
