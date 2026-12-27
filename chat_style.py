"""Trusted group nicknames and the bounded final-reply plan."""
import re
import unicodedata

NAME_PREFERENCES = {
    '範例甲': 'Alpha', '范例甲': 'Alpha', 'ExampleAlpha': 'Alpha', 'Alpha': 'Alpha',
    '雨': 'Beta', 'Beta': 'Beta', 'ExampleGamma': 'Gamma', 'Gamma': 'Gamma',
    '範例管理員': '主人', '范例管理员': '主人', 'ExampleOwner': '主人',
    '星雲': '小星兒', '星云': '小星兒', '小星兒': '小星兒', '小星儿': '小星兒',
    '範例丁': '範例丁', '範例戊': 'Delta', '范例戊': 'Delta', 'Delta': 'Delta',
}
EMOTIONS = ('angry', 'happy', 'sad', 'surprised', 'confused', 'shy', 'tired', 'amused', 'thoughtful', 'neutral')
MODES = ('normal', 'shy', 'confused', 'refusal', 'serious', 'skip')
REPLY_PLAN_TOOL = {'type': 'function', 'function': {
    'name': 'compose_group_reply',
    'description': '每次文字回复或情绪判断都用此工具提交最终回复计划，不直接输出文字。普通回复默认一句或几个字；句末不用句号，两句用换行分开。shy=害羞短句与害羞GIF；confused=只发困惑GIF，text为空；refusal=可爱短句或空文字，程序可选配生气图；serious=认真关怀或安全求助，不配图；skip=当前普通群聊不值得接话，text必须为空，不发送任何内容。',
    'parameters': {'type': 'object', 'properties': {
        'text': {'type': 'string', 'maxLength': 120},
        'emotion': {'type': 'string', 'enum': list(EMOTIONS)},
        'mode': {'type': 'string', 'enum': list(MODES)},
        'needs_two_sentences': {'type': 'boolean', 'description': '仅当两句话缺一不可时true；感谢、成果、简单接话必须false。'},
    }, 'required': ['text', 'emotion', 'mode', 'needs_two_sentences'], 'additionalProperties': False},
}}


def reply_plan(args):
    if (not isinstance(args, dict) or set(args) != {'text', 'emotion', 'mode', 'needs_two_sentences'}
            or not isinstance(args['text'], str) or len(args['text']) > 120
            or args['emotion'] not in EMOTIONS or args['mode'] not in MODES
            or type(args['needs_two_sentences']) is not bool):
        return {'error': '请按工具字段提交简短回复及当前情绪。'}
    text = args['text'].strip()
    mode = args['mode']
    if mode == 'skip':
        if text:
            return {'error': 'skip模式必须提交空文本。'}
        return {'finish_reply': True, 'text_reply': '', 'response_mode': 'skip',
                'emotion': 'neutral', 'needs_two_sentences': False}
    if mode == 'normal' and args['emotion'] == 'shy':
        mode = 'shy'
    if mode == 'confused':
        text = ''
    elif not text and mode != 'refusal':
        return {'error': '此模式需要一句或几个字的自然回复。'}
    emotion = {'refusal': 'angry', 'confused': 'confused', 'shy': 'shy'}.get(mode, args['emotion'])
    return {'finish_reply': True, 'text_reply': text, 'response_mode': mode,
            'emotion': emotion, 'needs_two_sentences': args['needs_two_sentences']}


def trusted_nicknames(roster, configured=None, owner_id=''):
    aliases, sources = {}, {}
    configured = configured or {}
    bound_targets = {value for value in configured.values() if isinstance(value, str)}
    name_users = {}
    for user, names in roster.items():
        for name in [user, *names]:
            name_users.setdefault(name, set()).add(user)
    for user, names in roster.items():
        choices = {NAME_PREFERENCES[n] for n in [user, *names]
                   if n in NAME_PREFERENCES and len(name_users[n]) == 1}
        preferred = configured.get(user)
        if not preferred:
            choices -= bound_targets
        if owner_id and user != owner_id:
            choices.discard('主人')
        if user == owner_id:
            preferred = '主人'
        if not preferred and len(choices) == 1:
            preferred = choices.pop()
        if not isinstance(preferred, str) or preferred not in set(NAME_PREFERENCES.values()):
            continue
        aliases[user] = preferred
        for name in [user, *names]:
            if name and name != preferred:
                sources.setdefault(name, set()).add(preferred)
    replacements = {name: next(iter(targets)) for name, targets in sources.items() if len(targets) == 1}
    return aliases, replacements


def normalize_names(text, replacements):
    # One pass prevents chains (ExampleGamma -> Gamma -> another label).
    if not replacements:
        return text
    terms = []
    for source in sorted(replacements, key=len, reverse=True):
        escaped = re.escape(source)
        if len(source) == 1 or re.fullmatch(r'[A-Za-z0-9_]+', source):
            escaped = r'(?<!\w)' + escaped + r'(?!\w)'
        terms.append(escaped)
    return re.sub('|'.join(terms), lambda m: replacements[m.group()], text)


def split_reply_messages(text, limit=2):
    closers = r'''」』”’"'`»\)）】\]}'''
    pieces = []
    for line in re.split(r'[\r\n]+', text.strip()):
        # Remove invisible suffix characters even when they sit before a closing quote.
        end = len(line)
        while end and (line[end - 1].isspace() or line[end - 1] in closers or
                       unicodedata.category(line[end - 1]) == 'Cf'):
            end -= 1
        line = line[:end] + ''.join(char for char in line[end:] if unicodedata.category(char) != 'Cf')
        for match in re.finditer(r'.+?(?:[。｡！？!?]+[' + closers + r']*|[.．]+[' + closers + r']*(?=\s|$)|$)', line):
            part = match.group().strip()
            part = re.sub(r'[.。｡．]+(?=[' + closers + r']*$)', '', part).strip()
            if part and re.search(r'[\w\u3400-\u9fff]', part):
                pieces.append(part)
    return pieces[:limit]


def compact_reply(text, needs_two=False):
    return '\n'.join(split_reply_messages(text, 2 if needs_two else 1))
