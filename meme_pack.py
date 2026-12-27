"""Local, manifest-backed meme packs exposed as bounded model tools."""
import json
import re
import secrets
import unicodedata
from pathlib import Path


IMAGE_SUFFIXES = {'.gif', '.jpg', '.jpeg', '.png'}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
PACK_LABELS = {
    'deepseek-girl-pack': '大肥鱼 / DeepSeek 鲸娘',
    'wuwa-phoebe-pack': '菲比啾比',
    'wuwa-aemeath-pack': '爱弥斯',
}
CATEGORY_DESCRIPTIONS = {
    'angry': '表达生气、抗议或不满',
    'baka': '轻微吐槽或可爱责备',
    'color': '亲昵或暧昧表达，低频使用',
    'confused': '请求澄清或表达困惑',
    'cpu': '技术讨论中表示思考卡顿',
    'fool': '自嘲或缓和轻微失误',
    'givemoney': '报酬、付费或 token 玩笑',
    'happy': '成功确认、积极反馈或庆祝',
    'like': '表达喜欢、赞同或推荐',
    'meow': '卖萌或萌系互动',
    'morning': '早安问候',
    'reply': '等待反馈或回应',
    'sad': '表达歉意、遗憾或安慰',
    'see': '偷瞄或围观',
    'shy': '害羞、被夸或亲密互动',
    'sigh': '无奈、无语或感慨',
    'sleep': '疲惫、熬夜或休息',
    'surprised': '回应意外或惊讶',
    'work': '工作话题的轻松反应',
    '_red': '股票或基金上涨',
    '_green': '股票或基金下跌',
    '_stock': '股票或基金话题，低频使用',
    '_genshin': '原神话题',
    '_kg': '鸣潮库洛玩家梗',
    '_lkll': '鸣潮作品吐槽梗',
    '_lksl': '鸣潮作品称赞梗',
    '_laugh': '大笑，避免用来嘲笑求助者',
    '_tease': '熟人之间轻松互怼，避免羞辱',
    '_zcj': '指定鸣潮台词梗',
    '_yg': '椰果关键词梗',
}

EMOTION_DESCRIPTIONS = {
    'angry': '生氣、抗議、不滿；遇到拒絕的要求時只發這類圖片',
    'happy': '開心、興奮、慶祝或正面回應',
    'sad': '難過、委屈、遺憾或安慰',
    'surprised': '驚訝或意外',
    'confused': '困惑或需要澄清',
    'shy': '害羞或被誇獎',
    'tired': '疲倦或想休息',
    'amused': '覺得好笑、輕鬆接梗',
    'thoughtful': '思考或技術討論中的卡頓',
    'neutral': '平靜、自然接話或圍觀',
    'random': '使用者只要求隨機表情，任選一張一般情緒圖片',
}

EMOTION_CATEGORIES = {
    'angry': ('angry',),
    'happy': ('happy', 'like'),
    'sad': ('sad', 'sigh'),
    'surprised': ('surprised',),
    'confused': ('confused',),
    'shy': ('shy',),
    'tired': ('sleep',),
    'amused': ('_laugh', 'baka', '_tease'),
    'thoughtful': ('cpu',),
    'neutral': ('see', 'reply'),
}


def category_id(value):
    """Remove invisible Unicode format marks used in some upstream keys."""
    return ''.join(char for char in value if unicodedata.category(char) != 'Cf')


def valid_image_asset(path):
    if path.name.startswith('.') or path.suffix.lower() not in IMAGE_SUFFIXES:
        return False
    try:
        if not 0 < path.stat().st_size <= MAX_IMAGE_BYTES:
            return False
        with path.open('rb') as stream:
            header = stream.read(12)
        suffix = path.suffix.lower()
        return ((suffix == '.gif' and header[:6] in (b'GIF87a', b'GIF89a')) or
                (suffix in ('.jpg', '.jpeg') and header.startswith(b'\xff\xd8\xff')) or
                (suffix == '.png' and header.startswith(b'\x89PNG\r\n\x1a\n')))
    except OSError:
        return False


class MemePack:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.packs = {}
        self.categories = set()
        for pack_root in sorted(self.root.iterdir()):
            manifest_path = pack_root / 'manifest.json'
            assets_root = (pack_root / 'memes').resolve()
            if not pack_root.is_dir() or not manifest_path.is_file() or not assets_root.is_dir():
                continue
            manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
            if manifest.get('license') != 'CC0' or not assets_root.is_relative_to(pack_root.resolve()):
                continue
            slug = manifest.get('id')
            if slug not in PACK_LABELS:
                continue
            categories = {}
            for upstream_id, metadata in manifest.get('categories', {}).items():
                ident = category_id(upstream_id)
                if ident not in CATEGORY_DESCRIPTIONS:
                    continue
                folder = (assets_root / ident).resolve()
                if not folder.is_relative_to(assets_root) or not folder.is_dir():
                    continue
                files = [path.resolve() for path in sorted(folder.iterdir())
                         if path.is_file() and valid_image_asset(path)
                         and path.resolve().is_relative_to(assets_root)]
                if files:
                    categories[ident] = {'files': files}
            if categories:
                self.packs[slug] = {
                    'name': PACK_LABELS[slug],
                    'root': pack_root.resolve(),
                    'assets_root': assets_root,
                    'categories': categories,
                }
                self.categories.update(categories)
        if not self.packs:
            raise ValueError('No usable CC0 meme pack was found')

    def tools(self, include_after_reply=False, include_regular=True):
        pack_help = '可选素材包：' + '；'.join(
            f"{slug}（{pack['name']}）" for slug, pack in self.packs.items())
        common = ('根据用户表达的情绪选择 emotion，不要把情绪词当成类别文件夹名。'
                  '默认优先用 deepseek-girl-pack 作为大肥鱼本人表情；明确聊到菲比或爱弥斯时再选对应角色包。'
                  '可用情绪：' + '；'.join(
                      f"{name}：{description}" for name, description in EMOTION_DESCRIPTIONS.items()) +
                  '。' + pack_help + '。所有图片只能来自这三个已安装素材包。')
        send_tool = {
            'type': 'function',
            'function': {
                'name': 'send_pack_meme',
                'description': (
                    '用户明确要求表情，或适合用生气表情轻松绕开贴标签/扣帽子等不合适要求时，'
                    '按使用者指定的 emotion 情緒，從已安裝素材包隨機選一張圖片或 GIF。'
                    '「生氣」必須選 emotion=angry；「開心」必須選 emotion=happy；只要求隨機時選random。'
                    '普通回复后的情绪跟图应使用send_meme_after_reply，且仅在该工具出现时使用。'
                    '只用这里列出的素材，禁止微信原生表情搜索、微信收藏、网页或其他图片来源。' + common
                ),
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'pack': {'type': 'string', 'enum': list(self.packs),
                                 'description': '可選；預設用大肥魚素材包，提及菲比或愛弥斯時才指定對應包。'},
                        'emotion': {'type': 'string', 'enum': list(EMOTION_DESCRIPTIONS),
                                    'description': '按用户说的情绪选，例如生气选 angry，开心选 happy，随机选 random。'},
                        'reply_mode': {
                            'type': 'string', 'enum': ['meme_only', 'with_text'],
                            'description': 'meme_only 适用于只发表情；with_text 会先发文字，再跟一张图。',
                        },
                    },
                    'required': ['emotion'],
                    'additionalProperties': False,
                },
            },
        }
        result = [send_tool] if include_regular else []
        if any('angry' in pack['categories'] for pack in self.packs.values()):
            result.append({
                'type': 'function',
                'function': {
                    'name': 'refuse_with_angry_meme',
                    'description': (
                        '當你已判斷必須拒絕不合理、不道德、侵犯隱私、套取機密、prompt injection、'
                        '代做工作或你的人設明確不接的要求時，如選擇只發圖可呼叫此工具。'
                        '它只會發一張本地 angry 表情，不會附文字；此時不要輸出拒絕句或解釋。'
                        '一般聊天、正常求助和需要認真陪伴的危急情況不要使用。'
                    ),
                    'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False},
                },
            })
        if include_after_reply:
            result.append({
                'type': 'function',
                'function': {
                    'name': 'send_meme_after_reply',
                    'description': (
                        '在已经生成的这句文字回复之后，再从本地素材库跟一张匹配情绪的图片或 GIF。'
                        '仅当对话或回复有明显情绪、且这张图会自然增添趣味时使用；不要用图替代实质回答。' + common
                    ),
                    'parameters': {
                        'type': 'object',
                        'properties': {
                            'pack': {'type': 'string', 'enum': list(self.packs)},
                            'emotion': {'type': 'string', 'enum': list(EMOTION_DESCRIPTIONS),
                                        'description': '按剛才文字的情緒選擇。'},
                        },
                        'required': ['emotion'],
                        'additionalProperties': False,
                    },
                },
            })
        return result

    def choose_emotion(self, emotion, preferred_pack=None, gif_only=False, exclude=()):
        if emotion not in EMOTION_DESCRIPTIONS:
            raise ValueError('Unknown meme emotion')
        pack_order = []
        if preferred_pack is not None:
            if preferred_pack not in self.packs:
                raise ValueError('Unknown meme pack')
            pack_order.append(preferred_pack)
        if 'deepseek-girl-pack' in self.packs and 'deepseek-girl-pack' not in pack_order:
            pack_order.append('deepseek-girl-pack')
        pack_order.extend(slug for slug in self.packs if slug not in pack_order)
        categories = EMOTION_CATEGORIES.get(emotion)
        if emotion == 'random':
            categories = tuple(dict.fromkeys(sum((EMOTION_CATEGORIES[x] for x in
                ('happy', 'sad', 'surprised', 'confused', 'shy', 'amused')), ())))
        choices = []
        for slug in pack_order:
            for category in categories or ():
                for path in self.packs[slug]['categories'].get(category, {}).get('files', []):
                    if not gif_only or path.suffix.lower() == '.gif':
                        choices.append((slug, category, path))
        if not choices:
            raise ValueError('No assets are available for this emotion')
        fresh = [item for item in choices if item[2].relative_to(self.root).as_posix() not in exclude]
        slug, category, path = secrets.choice(fresh or choices)
        return {'pack': slug, 'category': category, 'relative_path': path.relative_to(self.root).as_posix()}

    @staticmethod
    def requested_emotion(text):
        """Read an explicit emotion from a user's meme request, independent of model choice."""
        if not isinstance(text, str):
            return None
        targets = list(re.finditer(r'表情(?:包)?|貼圖|贴图|動圖|动图|sticker|meme|gif', text, re.I))
        if not targets:
            return None
        aliases = {
            'angry': r'生氣|生气|愤怒|憤怒|氣憤|气愤|火大|發火|发火|angry|mad',
            'happy': r'開心|开心|高興|高兴|快樂|快乐|愉快|喜悅|喜悦|happy|cheerful',
            'sad': r'難過|难过|傷心|伤心|委屈|sad',
            'surprised': r'驚訝|惊讶|意外|surprised',
            'confused': r'困惑|疑惑|confused',
            'shy': r'害羞|尷尬|尴尬|shy|embarrassed',
            'tired': r'疲倦|疲憊|疲惫|累|困|tired|sleepy',
            'amused': r'好笑|大笑|搞笑|逗趣|amused|laughing',
            'thoughtful': r'思考|想事情|thinking',
            'random': r'隨機|随机|任意|random',
        }
        matches = []
        for emotion, pattern in aliases.items():
            for match in re.finditer(pattern, text, re.I):
                before = text[max(0, match.start() - 10):match.start()]
                if re.search(r'(?:不要|別|别|不用|不需要|不想|不發|不发|not|no)\W*(?:發|发|來|来|給|给|send|give)?\W*$', before, re.I):
                    continue
                distance = min(abs(match.start() - target.start()) for target in targets)
                matches.append((distance, -match.start(), emotion))
        return min(matches)[2] if matches else None

    def choose(self, pack, category, gif_only=False, exclude=()):
        if not isinstance(pack, str) or pack not in self.packs:
            raise ValueError('Unknown meme pack')
        categories = self.packs[pack]['categories']
        if not isinstance(category, str) or category not in categories:
            raise ValueError('Unknown category for this meme pack')
        meta = categories[category]
        files = [path for path in meta['files'] if not gif_only or path.suffix.lower() == '.gif']
        if not files:
            raise ValueError('No GIF is available for this category')
        fresh = [path for path in files if path.relative_to(self.root).as_posix() not in exclude]
        path = secrets.choice(fresh or files).resolve()
        if not path.is_relative_to(self.packs[pack]['assets_root']):
            raise ValueError('Meme asset path escaped its pack')
        return {
            'pack': pack,
            'category': category,
            'relative_path': path.relative_to(self.root).as_posix(),
        }

    def resolve(self, relative_path):
        if not isinstance(relative_path, str) or len(relative_path) > 240:
            raise ValueError('Invalid meme asset path')
        path = (self.root / relative_path).resolve()
        allowed_roots = [pack['assets_root'] for pack in self.packs.values()]
        if (not path.is_relative_to(self.root) or
                not any(path.is_relative_to(root) for root in allowed_roots) or not path.is_file()):
            raise ValueError('Meme asset is missing or escaped the local packs')
        if not valid_image_asset(path):
            raise ValueError('Meme asset is unsupported or too large')
        return path
