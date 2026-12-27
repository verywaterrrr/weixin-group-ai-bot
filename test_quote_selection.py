import contextlib
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bot import Bot, table_for


class QuoteSelectionTests(unittest.TestCase):
    def setUp(self):
        self.group = '123@chatroom'
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.table = table_for(self.group)
        self.db.execute('CREATE TABLE Name2Id(user_name TEXT)')
        self.db.executemany('INSERT INTO Name2Id VALUES(?)', [('alice',), ('bob',)])
        self.db.execute('CREATE TABLE ' + self.table + ' (local_id INTEGER, server_id INTEGER, '
                        'real_sender_id INTEGER, create_time INTEGER, sort_seq INTEGER, '
                        'local_type INTEGER, message_content TEXT)')
        self.db.execute('INSERT INTO ' + self.table + ' VALUES(1,101,1,10,1,1,?)', ('hello',))
        self.bot = Bot.__new__(Bot)
        self.bot.trigger_anchor = lambda _: dict(self.db.execute(
            'SELECT m.*,n.user_name AS sender FROM ' + self.table +
            ' m JOIN Name2Id n ON n.rowid=m.real_sender_id WHERE local_id=1').fetchone())
        self.trigger = {'group_id': self.group, 'shard': 'message_0.db', 'local_id': 1}
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(patch('bot.databases', return_value=(Path('/db'), [Path('/db/message_0.db')])))
        @contextlib.contextmanager
        def snapshot(_):
            yield self.db
        self.stack.enter_context(patch('bot.snapshot', snapshot))
        self.stack.enter_context(patch('bot.member_names', return_value={'alice': ['Alice'], 'bob': ['Bob']}))

    def tearDown(self):
        self.stack.close()
        self.db.close()

    def add(self, ident, kind, content, sender=2, sequence=None):
        self.db.execute('INSERT INTO ' + self.table + ' VALUES(?,?,?,10,?,?,?)',
                        (ident, ident + 100, sender, ident if sequence is None else sequence, kind, content))

    def test_only_later_text_requires_quote_and_same_speaker_duplicate_is_rejected(self):
        self.add(2, 47, 'sticker')
        self.add(3, 3, 'image')
        self.assertIsNone(self.bot.quote_target_if_covered(self.trigger))
        self.add(4, 1, 'later')
        self.assertEqual(self.bot.quote_target_if_covered(self.trigger)['server_id'], '101')
        self.add(5, 1, 'hello', sender=1)
        with self.assertRaisesRegex(RuntimeError, 'ambiguous'):
            self.bot.quote_target_if_covered(self.trigger)

    def test_identical_text_from_another_member_can_be_verified_by_sender(self):
        self.add(2, 1, 'hello')
        target = self.bot.quote_target_if_covered(self.trigger)
        self.assertEqual(target['server_id'], '101')
        self.assertEqual(target['sender_names'], ['Alice'])
        self.assertTrue(target['require_sender_preview'])

    def test_same_timestamp_and_sequence_use_local_message_order(self):
        self.add(2, 1, 'later', sequence=1)
        self.assertEqual(self.bot.quote_target_if_covered(self.trigger)['server_id'], '101')

    def test_new_duplicate_after_selection_blocks_submission(self):
        from bot_ui.quote_ui import verify_source

        self.add(2, 1, 'later')
        target = self.bot.quote_target_if_covered(self.trigger)
        verify_source(self.group, target['source'])
        self.add(3, 1, 'hello', sender=1)
        with self.assertRaisesRegex(RuntimeError, 'source changed'):
            verify_source(self.group, target['source'])

    def make_send_fixture(self):
        bot = self.bot
        bot.config = {'mode': 'send', 'max_age_seconds': 300}
        bot.state = sqlite3.connect(':memory:')
        self.addCleanup(bot.state.close)
        bot.state.row_factory = sqlite3.Row
        bot.state.executescript("""
            CREATE TABLE replies(id INTEGER PRIMARY KEY, group_id TEXT, shard TEXT, local_id INTEGER,
                                 created INTEGER, prompt TEXT, reply TEXT, status TEXT);
            CREATE TABLE reply_parts(reply_id INTEGER, part_index INTEGER, text TEXT,
                                    status TEXT, sent_at INTEGER, server_id INTEGER);
            CREATE TABLE meme_jobs(reply_id INTEGER, status TEXT);
            CREATE TABLE reply_origins(reply_id INTEGER, kind TEXT);
            CREATE TABLE quote_diagnostics(reply_id INTEGER, phase TEXT, reason TEXT, checked INTEGER);
            INSERT INTO reply_origins VALUES(1,'mention');
        """)
        bot.state.execute("INSERT INTO replies VALUES(1,?,?,1,10,'hello','answer','ready')",
                          (self.group, self.trigger['shard']))
        bot.nickname_profile = Mock(return_value=({}, {}))
        bot.verify_group = Mock()
        bot.ui = Mock()
        bot.confirm = Mock()
        bot.record_followup_session = Mock()
        return bot

    def test_send_uses_native_quote_and_confirms_original_server_id(self):
        self.add(2, 1, 'later')
        bot = self.make_send_fixture()
        with patch('bot.time.time', return_value=12):
            bot.send(1)
        self.assertEqual([call.args[0] for call in bot.ui.call_args_list], ['ready', 'send-quote'])
        self.assertEqual(bot.ui.call_args.kwargs['quote_source']['server_id'], '101')
        self.assertEqual(bot.confirm.call_args.kwargs['quote_id'], '101')

    def test_second_direct_mention_still_sends_when_quote_is_ambiguous(self):
        self.add(2, 1, 'hello', sender=1)
        bot = self.make_send_fixture()
        with patch('bot.time.time', return_value=12):
            bot.send(1)
        self.assertEqual([call.args[0] for call in bot.ui.call_args_list], ['ready', 'send'])
        self.assertIsNone(bot.ui.call_args.kwargs['coverage_guard'])
        self.assertIsNone(bot.confirm.call_args.kwargs['quote_id'])
        self.assertEqual(bot.state.execute('SELECT phase FROM quote_diagnostics').fetchone()[0], 'fallback')

    def test_newer_text_detected_while_pasting_can_fall_back_safely(self):
        bot = self.make_send_fixture()

        def ui(action, group_id, **values):
            if action == 'send' and values['coverage_guard']:
                self.add(2, 1, 'hello', sender=1)
                return 'Newer text detected; draft cleared'
            return 'Reply submitted'

        bot.ui.side_effect = ui
        with patch('bot.time.time', return_value=12):
            bot.send(1)
        self.assertEqual([call.args[0] for call in bot.ui.call_args_list], ['ready', 'send', 'send'])
        self.assertIsNone(bot.ui.call_args.kwargs['coverage_guard'])
        self.assertIsNone(bot.confirm.call_args.kwargs['quote_id'])

    def test_ambiguous_quote_for_optional_turn_still_stops(self):
        self.add(2, 1, 'hello', sender=1)
        bot = self.make_send_fixture()
        bot.state.execute("UPDATE reply_origins SET kind='proactive'")
        with patch('bot.time.time', return_value=12), self.assertRaisesRegex(RuntimeError, 'ambiguous'):
            bot.send(1)
        self.assertEqual([call.args[0] for call in bot.ui.call_args_list], ['ready'])
        self.assertEqual(bot.state.execute('SELECT status FROM replies').fetchone()[0], 'quote_unavailable')

    def test_confirmation_checks_the_referenced_server_id(self):
        self.bot.config = {'bot_id': 'bob'}
        xml = ('<msg><appmsg><title>answer</title><type>57</type><refermsg>'
               '<svrid>101</svrid></refermsg></appmsg></msg>')
        self.add(2, 49, xml)
        self.assertEqual(self.bot.delivery_matches(self.group, 'answer', 10, quote_id='101'), [102])
        self.assertEqual(self.bot.delivery_matches(self.group, 'answer', 10, quote_id='999'), [])

    def test_final_send_guard_ignores_media_but_detects_new_text(self):
        from bot_ui.quote_ui import covered_by_newer_text
        guard = {'shard': 'message_0.db', 'local_id': 1}
        self.add(2, 47, 'sticker')
        self.add(3, 3, 'picture')
        self.assertFalse(covered_by_newer_text(self.group, guard))
        self.add(4, 1, 'later')
        self.assertTrue(covered_by_newer_text(self.group, guard))


class QuoteMenuTests(unittest.TestCase):
    def test_context_menu_accepts_split_ocr_text_and_different_order(self):
        from bot_ui.quote_ui import menu_options
        rows = [('引', 12, 8, 12, 18), ('用', 25, 8, 12, 18),
                ('複', 12, 44, 12, 18), ('製', 25, 44, 12, 18)]
        self.assertEqual(menu_options(rows, 100, 200), {'quote': (124, 217), 'copy': (124, 253)})

    def test_sender_match_does_not_accept_a_shared_suffix(self):
        from bot_ui.quote_ui import sender_preview_matches
        self.assertFalse(sender_preview_matches('AnotherAlice:hello', ['Alice']))
        self.assertTrue(sender_preview_matches('Alice:hello', ['Alice']))

    def test_left_and_above_popup_is_adjacent_to_action(self):
        from bot_ui.quote_ui import popup_near_point
        self.assertTrue(popup_near_point(125, 220, 100, 140, (224, 360), 1))
        self.assertFalse(popup_near_point(125, 220, 100, 140, (224, 100), 1))


if __name__ == '__main__':
    unittest.main()
