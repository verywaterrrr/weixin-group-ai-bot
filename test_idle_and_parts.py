import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock,patch
from zoneinfo import ZoneInfo
from bot import Bot,table_for
from chat_style import split_reply_messages
from idle_chatter import IdlePolicy


def hkt(hour,minute=0):
    return int(datetime(2026,11,5,hour,minute,tzinfo=ZoneInfo('Asia/Hong_Kong')).timestamp())


def schema(c):
    c.executescript('''
      CREATE TABLE replies(id INTEGER PRIMARY KEY,group_id TEXT,shard TEXT,local_id INTEGER,created INTEGER,prompt TEXT,reply TEXT,status TEXT);
      CREATE TABLE reply_parts(reply_id INTEGER,part_index INTEGER,text TEXT,status TEXT,sent_at INTEGER,server_id INTEGER,PRIMARY KEY(reply_id,part_index));
      CREATE TABLE meme_jobs(reply_id INTEGER PRIMARY KEY,group_id TEXT,relative_path TEXT,category TEXT,delivery_mode TEXT,status TEXT,created INTEGER);
      CREATE TABLE idle_chatter_state(group_id TEXT PRIMARY KEY,activity_at INTEGER,due INTEGER,last_attempt INTEGER DEFAULT 0,last_sent INTEGER DEFAULT 0,status TEXT);
      CREATE TABLE idle_chatter_jobs(reply_id INTEGER PRIMARY KEY,group_id TEXT,activity_at INTEGER);
      CREATE TABLE reply_origins(reply_id INTEGER PRIMARY KEY,kind TEXT);
    ''')


class IdleChatterTests(unittest.TestCase):
    def test_cross_midnight_idle_policy(self):
        p=IdlePolicy({'idle_chatter_enabled':True,'idle_chatter_group_ids':['one'],
                      'idle_chatter_start_hour':10,'idle_chatter_end_hour':2,
                      'idle_chatter_quiet_seconds':1800, 'idle_chatter_jitter_seconds':600})
        g={'group_id':'one','group_name':'ExampleGroup'}
        for hour in (0,1,10,22,23): self.assertTrue(p.allows(g,hkt(hour)))
        for hour in (2,9): self.assertFalse(p.allows(g,hkt(hour)))
        self.assertEqual(p.due(1000,0,0),4600)

    def policy(self):
        return IdlePolicy({'idle_chatter_enabled':True,'idle_chatter_group_ids':['one']})

    def make_bot(self,activity):
        b=Bot.__new__(Bot)
        b.config={'mode':'send','bot_id':'bot','max_age_seconds':300,'system_prompt':'可愛群友'}
        b.state=sqlite3.connect(':memory:');b.state.row_factory=sqlite3.Row;schema(b.state)
        self.addCleanup(b.state.close)
        b.idle_policy=self.policy();b._idle_next_check={};b.ai=Mock();b.memes=None
        b.ai.complete.return_value=('OK', {})
        b.require_group=Mock(return_value={'group_id':'one','group_name':'ExampleGroup'})
        b.idle_snapshot=Mock(return_value=(activity,[]))
        def sent(ident):b.state.execute("UPDATE replies SET status='confirmed' WHERE id=?",(ident,))
        b.send=Mock(side_effect=sent)
        return b

    def run_idle(self,b,now,text='啊啊啊好無聊。'):
        with patch('bot.time.time',return_value=now),patch('bot.random.randint',return_value=0),patch(
             'bot.chat_complete',return_value=(text,{'response_mode':'normal','emotion':'amused'})) as model:
            b.process_idle_chatter('one')
        return model

    def test_hours_and_group_scope_use_hong_kong_time(self):
        p=self.policy();g={'group_id':'one','group_name':'ExampleGroup'}
        self.assertFalse(p.allows(g,hkt(9,59)));self.assertTrue(p.allows(g,hkt(10)))
        self.assertTrue(p.allows(g,hkt(21,59)));self.assertFalse(p.allows(g,hkt(22)))
        self.assertFalse(p.allows({'group_id':'other','group_name':'ExampleGroup'},hkt(12)))

    def test_idle_delay_is_between_60_and_90_minutes(self):
        p=self.policy();self.assertEqual(p.due(1000,0,0),4600)
        self.assertEqual(p.due(1000,2000,1800),7400)

    def test_no_post_before_60_minutes(self):
        b=self.make_bot(hkt(12)-3599);model=self.run_idle(b,hkt(12))
        b.send.assert_not_called();model.assert_not_called()

    def test_one_idle_post_until_humans_return_even_after_restart(self):
        b=self.make_bot(hkt(12)-4000);self.run_idle(b,hkt(12));b.send.assert_called_once()
        self.assertEqual(b.state.execute('SELECT reply FROM replies').fetchone()[0], '啊啊啊好無聊。')
        b._idle_next_check={};self.run_idle(b,hkt(12,1));b.send.assert_called_once()
        b._idle_next_check={};self.run_idle(b,hkt(14));b.send.assert_called_once()

    def test_new_human_activity_rearms_schedule_with_full_wait(self):
        b = self.make_bot(hkt(10))
        self.run_idle(b, hkt(11))
        b.send.assert_called_once()
        b.idle_snapshot.return_value = (hkt(11, 10), [])
        self.run_idle(b, hkt(12, 9))
        b.send.assert_called_once()
        b._idle_next_check.clear()
        model = self.run_idle(b, hkt(12, 10), '好想買個會發光的鍵帽')
        payload = json.loads(model.call_args.args[1][1]['content'])
        self.assertEqual(payload['recent_idle_openers_to_avoid'], ['啊啊啊好無聊。'])
        self.assertEqual(b.send.call_count, 2)

    def test_legacy_45_minute_due_is_rescheduled(self):
        old = hkt(11)
        b = self.make_bot(old)
        b.state.execute("INSERT INTO idle_chatter_state VALUES('one',?,?,0,0,'scheduled')",
                        (old, old + 2700))
        self.run_idle(b, hkt(11, 50))
        b.send.assert_not_called()
        self.assertEqual(b.state.execute('SELECT due FROM idle_chatter_state').fetchone()[0], old + 3600)

    def test_new_group_activity_during_generation_cancels_post(self):
        old=hkt(12)-4000;b=self.make_bot(old)
        b.idle_snapshot.side_effect=[(old,[]),(hkt(12),[])]
        self.run_idle(b,hkt(12));b.send.assert_not_called()
        self.assertEqual(b.state.execute('SELECT status FROM replies').fetchone()[0],'cancelled')

    def test_serious_context_can_skip_a_whole_idle_attempt(self):
        b=self.make_bot(hkt(12)-4000)
        with patch('bot.time.time',return_value=hkt(12)),patch('bot.random.randint',return_value=0),patch(
                'bot.chat_complete',return_value=('',{'response_mode':'idle_skip','emotion':'neutral'})):
            b.process_idle_chatter('one')
        b.send.assert_not_called();self.assertEqual(b.state.execute('SELECT status FROM idle_chatter_state').fetchone()[0],'skipped')

    def test_review_sees_old_chat_and_can_block_a_generated_opener(self):
        activity = hkt(10)
        b = self.make_bot(activity)
        context = [{'speaker_type': 'member', 'text': '今天有件難過的事'}]
        b.idle_snapshot.return_value = (activity, context)
        b.ai.complete.return_value = ('SKIP', {})
        model = self.run_idle(b, hkt(12))
        self.assertNotIn(context[0]['text'], model.call_args.args[1][1]['content'])
        self.assertIn(context[0]['text'], b.ai.complete.call_args.args[0][1]['content'])
        b.send.assert_not_called()

    def test_idle_plan_rejects_questions_cantonese_and_repeats(self):
        b = self.make_bot(hkt(10))
        previous = ['突然想買一台拍立得！']
        with patch('bot.chat_complete') as model:
            b.generate_idle_opener(previous)
        handle = model.call_args.kwargs['tool_handler']
        for text in ('你們想吃什麼？', '最近有冇想買嘅嘢', '突然想買一台拍立得', '大家覺得呢',
                     '電梯裡的鏡子到底是為了讓人照，還是讓人別嫌等得久'):
            with self.subTest(text=text):
                plan = handle('compose_group_reply', dict(text=text, mode='normal',
                              emotion='neutral', needs_two_sentences=False))
                self.assertIn('error', plan)
        plan = handle('compose_group_reply', dict(text='想買一盞蘑菇造型的夜燈', mode='normal',
                      emotion='neutral', needs_two_sentences=False))
        self.assertEqual(plan['text_reply'], '想買一盞蘑菇造型的夜燈')

    def test_photo_counts_as_activity_but_system_notice_does_not(self):
        b=self.make_bot(0); del b.idle_snapshot
        c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;self.addCleanup(c.close)
        c.execute('CREATE TABLE Name2Id(user_name TEXT)');c.execute("INSERT INTO Name2Id VALUES('user')")
        t=table_for('one')
        c.execute('CREATE TABLE '+t+'(local_id INTEGER,create_time INTEGER,local_type INTEGER,message_content TEXT,real_sender_id INTEGER)')
        c.executemany('INSERT INTO '+t+' VALUES(?,?,?,?,?)',[(1,1000,1,'hello',1),(2,2000,3,'image',1),(3,3000,10000,'notice',1)])
        with patch('bot.databases',return_value=(Path('/db'),[Path('/db/message_0.db')])),patch('bot.snapshot',return_value=c):
            latest,_=Bot.idle_snapshot(b,'one')
        self.assertEqual(latest,2000)


    def test_opening_queues_one_cute_sticker_for_delivery_after_text(self):
        from meme_pack import MemePack
        b = self.make_bot(hkt(12) - 4000)
        b.memes = MemePack(Path(__file__).parent / 'meme_pack')
        deliver = b.send.side_effect

        def check_queue(reply_id):
            jobs = b.state.execute('SELECT * FROM meme_jobs WHERE reply_id=?', (reply_id,)).fetchall()
            self.assertEqual(len(jobs), 1)
            self.assertEqual((jobs[0]['category'], jobs[0]['delivery_mode'], jobs[0]['status']),
                             ('meow', 'after_text', 'queued'))
            self.assertTrue(jobs[0]['relative_path'].startswith('deepseek/'))
            deliver(reply_id)

        b.send.side_effect = check_queue
        self.run_idle(b, hkt(12))
        b.send.assert_called_once()

    def test_idle_sticker_cancelled_after_hours_or_when_humans_return(self):
        from meme_pack import MemePack
        for now,latest in ((hkt(22),hkt(20)),(hkt(12),hkt(12))):
            b=self.make_bot(hkt(10))
            b.memes=MemePack(Path(__file__).parent/'meme_pack')
            b.state.execute("INSERT INTO replies VALUES(1,'one','_idle',1,?,'idle','無聊啦','confirmed')",(now-5,))
            b.state.execute("INSERT INTO idle_chatter_jobs VALUES(1,'one',?)",(hkt(10),))
            b.idle_snapshot.return_value=(latest,[]);b.ui=Mock();b.verify_group=Mock();b.outgoing_meme_media=Mock(return_value={})
            row=b.state.execute('SELECT * FROM replies').fetchone()
            with patch('bot.time.time',return_value=now):
                b.queue_emotion_meme(row,'happy','after_text')
                self.assertEqual(b.send_queued_meme(1),'cancelled')
            self.assertEqual(b.state.execute('SELECT status FROM replies').fetchone()[0],'confirmed')
            self.assertEqual(b.state.execute('SELECT status FROM meme_jobs').fetchone()[0],'cancelled')
            b.ui.assert_not_called()


class ReplyPartTests(unittest.TestCase):
    def test_restart_marks_inflight_uncertain_and_cancels_remaining_parts(self):
        b=self.make_bot('hi'); b.state.execute("UPDATE replies SET status='sending'")
        b.state.execute("INSERT INTO reply_parts VALUES(1,0,'hi','sending',NULL,NULL)")
        b.state.execute("INSERT INTO reply_parts VALUES(1,1,'again','pending',NULL,NULL)")
        b.state.execute("INSERT INTO meme_jobs VALUES(1,'one','a','angry','after_text','queued',1)")
        b.recover_interrupted_deliveries()
        self.assertEqual(b.state.execute('SELECT status FROM replies').fetchone()[0],'delivery_uncertain')
        self.assertEqual([r[0] for r in b.state.execute('SELECT status FROM reply_parts ORDER BY part_index')], ['delivery_uncertain','cancelled'])
        self.assertEqual(b.state.execute('SELECT status FROM meme_jobs').fetchone()[0],'cancelled')

    def make_bot(self,text):
        b=Bot.__new__(Bot);b.config={'mode':'send','max_age_seconds':300};b.groups={'one':{}}
        b.state=sqlite3.connect(':memory:');b.state.row_factory=sqlite3.Row;schema(b.state)
        self.addCleanup(b.state.close)
        b.state.execute("INSERT INTO replies VALUES(1,'one','s',1,1000,'hello',?,'ready')",(text,))
        b.nickname_profile=Mock(return_value=({},{}));b.verify_group=Mock();b.ui=Mock()
        b.record_followup_session=Mock()
        return b

    def test_periods_removed_but_urls_decimals_questions_preserved(self):
        self.assertEqual(split_reply_messages('版本3.14。網址 https://example.com.'),['版本3.14','網址 https://example.com'])
        self.assertEqual(split_reply_messages('「真棒。」下一句？'),['「真棒」','下一句？'])

    def test_quoted_or_invisible_period_endings_are_removed(self):
        self.assertEqual(split_reply_messages("'hello.'"),["'hello'"])
        self.assertEqual(split_reply_messages('好呀.\u200b'),['好呀'])
        self.assertEqual(split_reply_messages('「好。\u200b」'),['「好」'])
        self.assertEqual(split_reply_messages('好｡'),['好'])

    def test_two_sentences_are_two_confirmed_ui_sends(self):
        b=self.make_bot('第一句。第二句。');b.delivery_matches=Mock(side_effect=[[111],[222]])
        with patch('bot.time.time',return_value=1001),patch('bot.time.sleep'):
            b.send(1)
        sent=[call.kwargs['text'] for call in b.ui.call_args_list if call.args[0]=='send']
        self.assertEqual(sent,['第一句','第二句'])
        self.assertEqual(b.state.execute('SELECT status FROM replies').fetchone()[0],'confirmed')
        self.assertEqual(b.record_followup_session.call_count,2)

    def test_duplicate_sentences_require_distinct_server_ids(self):
        b=self.make_bot('好呀。好呀。');b.delivery_matches=Mock(side_effect=[[111],[111],[111,222]])
        with patch('bot.time.time',return_value=1001),patch('bot.time.sleep'):
            b.send(1)
        self.assertEqual([row[0] for row in b.state.execute('SELECT server_id FROM reply_parts ORDER BY part_index')],[111,222])

    def test_first_send_uncertain_stops_second_message(self):
        b=self.make_bot('第一句。第二句。');b.ui.side_effect=[None,RuntimeError('disconnected')]
        with patch('bot.time.time',return_value=1001):
            with self.assertRaises(RuntimeError):b.send(1)
        self.assertEqual([row[0] for row in b.state.execute('SELECT status FROM reply_parts ORDER BY part_index')],['delivery_uncertain','cancelled'])
        self.assertEqual(sum(call.args[0]=='send' for call in b.ui.call_args_list),1)


    def test_second_title_check_failure_cancels_remaining_part(self):
        b=self.make_bot('第一句。第二句。');b.ui.side_effect=[None,None,RuntimeError('title changed')]
        b.delivery_matches=Mock(return_value=[111])
        with patch('bot.time.time',return_value=1001),patch('bot.time.sleep'):
            with self.assertRaises(RuntimeError):b.send(1)
        self.assertEqual(b.state.execute('SELECT status FROM replies').fetchone()[0],'delivery_uncertain')
        self.assertEqual([r[0] for r in b.state.execute('SELECT status FROM reply_parts ORDER BY part_index')],['confirmed','cancelled'])

    def test_cancelled_idle_job_cannot_block_ready_reply_loop(self):
        from idle_chatter import IdleCancelled
        b=self.make_bot('無聊啦。');b.idle_send_allowed=Mock(return_value=False)
        with patch('bot.time.time',return_value=1001):
            with self.assertRaises(IdleCancelled):b.send(1)
        self.assertEqual(b.state.execute('SELECT status FROM replies').fetchone()[0],'cancelled')
        b.ui.assert_not_called()


if __name__=='__main__':unittest.main()
