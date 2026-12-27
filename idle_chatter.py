"""Quiet-hour policy for optional, scoped group conversation starters."""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo


class IdleCancelled(RuntimeError):
    pass


class IdlePolicy:
    def __init__(self, config):
        self.enabled = config.get('idle_chatter_enabled', False) is True
        self.groups = config.get('idle_chatter_group_ids', [])
        self.names = config.get('idle_chatter_group_names', ['ExampleGroup'])
        self.timezone = ZoneInfo(config.get('idle_chatter_timezone', 'Asia/Hong_Kong'))
        self.start = config.get('idle_chatter_start_hour', 10)
        self.end = config.get('idle_chatter_end_hour', 22)
        self.quiet = 60 * 60
        self.jitter = 30 * 60
        if (type(self.start) is not int or type(self.end) is not int or
                not (0 <= self.start < 24 and 0 <= self.end <= 24 and self.start != self.end) or
                not isinstance(self.groups, list) or not isinstance(self.names, list) or
                not all(isinstance(value, str) for value in [*self.groups, *self.names])):
            raise ValueError('Invalid idle-chatter policy')

    def allows(self, group, now):
        scoped = group['group_id'] in self.groups if self.groups else group['group_name'] in self.names
        hour = datetime.fromtimestamp(now, self.timezone).hour
        in_hours = (self.start <= hour < self.end if self.start < self.end
                    else hour >= self.start or hour < self.end)
        return self.enabled and scoped and in_hours

    def due(self, activity, attempted, jitter):
        return max(activity, attempted or 0) + self.quiet + min(max(0, jitter), self.jitter)


IDLE_ANGLES = (
    '此刻的小情绪或随口感叹',
    '一件具体的小东西，突然想买、想吃或想试',
    '偶然想到的冷知识、画面或好玩的点子',
    '对某个日常细节的想象或轻微吐槽',
    '突然冒出来的游戏、音乐或动画念头',
    '一个奇怪又具体的联想',
)

IDLE_PROMPT = (
    '你是微信群里的虚拟群友大肥鱼。群里安静了一阵，有话想说就随手发一条。'
    '用自然的口语中文，可以用繁体或简体，禁止粤语词、粤语语法和粤语语气词。'
    '只写一句简短陈述或感叹。像在讲自己的念头，允许没人接话。'
    '别问问题、反问、点名、征集意见或发群聊主持式的开场白。'
    '本轮角度仅供灵感，自己挑一个具体细节，句首和句式要自然变化。'
    '用愿望、想象、看法或感叹来写。别用「刚刷到」「刚发现我的东西」「小时候玩过」等虚构亲历。'
    '最近发过的开场也仅用于避重，题材、笑点和起手句都要换，不要换几个字重说。'
    '如果群聊之前涉及坏事或严肃求助，或想不到合适的新内容，调用 skip_idle_chatter。'
    '其余情况用 compose_group_reply 提交 mode=normal、needs_two_sentences=false。'
)


def idle_messages(previous, angle):
    return [
        {'role': 'system', 'content': IDLE_PROMPT},
        {'role': 'user', 'content': json.dumps({
            'angle': angle,
            'recent_idle_openers_to_avoid': previous,
        }, ensure_ascii=False)},
    ]


_INVALID_OPENER = re.compile(
    r'[?？@]|[吗嗎么麼]$|到底.{0,45}(?:還是|还是|為什麼|为什么|怎麼|怎么)|'
    r'你們覺得|你们觉得|大家覺得|大家觉得|'
    r'有冇|你哋|我哋|佢|嘅|喺|乜|咩|咗|啲|嘢|唔|好攰|諗|谂|搵|吖|喎|㗎|啱|瞓|睇|買返|买返|肚餓'
)


def idle_text_key(text):
    return re.sub(r'[\W_]+', '', text).casefold()


def valid_idle_text(text, previous):
    key = idle_text_key(text)
    return (bool(key) and len(text) <= 60 and len(text.splitlines()) == 1
            and not _INVALID_OPENER.search(text.rstrip('。.!！… ~～'))
            and all(key != idle_text_key(item) for item in previous))


SKIP_IDLE_TOOL = {'type': 'function', 'function': {
    'name': 'skip_idle_chatter',
    'description': '群里此前在认真求助、经历坏事，或现在没有自然合适的话可说时，安静跳过这次主动发言',
    'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False},
}}
