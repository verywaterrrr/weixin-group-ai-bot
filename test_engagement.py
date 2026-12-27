import sqlite3
import unittest
from unittest.mock import Mock, patch
from bot import Bot


class EngagementRegressionTests(unittest.TestCase):
    def make_bot(self):
        b = Bot.__new__(Bot)
        b.config = {'bot_id': 'bot', 'max_age_seconds': 300, 'proactive_enabled': True}
        b.state = sqlite3.connect(':memory:')
        b.state.row_factory = sqlite3.Row
        b.state.executescript('''
          CREATE TABLE replies(id INTEGER PRIMARY KEY,group_id TEXT,shard TEXT,local_id INTEGER,created INTEGER,prompt TEXT,reply TEXT,status TEXT);
          CREATE TABLE proactive_checks(group_id TEXT,checked INTEGER,replied INTEGER);
          CREATE TABLE proactive_due(reply_id INTEGER PRIMARY KEY,due INTEGER);
          CREATE TABLE followup_sessions(group_id TEXT,sender_id TEXT,expires INTEGER,last_reply_id INTEGER);
          CREATE TABLE conversation_windows(group_id TEXT,reply_id INTEGER,opened INTEGER,expires INTEGER,PRIMARY KEY(group_id,reply_id));
          CREATE TABLE followup_due(reply_id INTEGER PRIMARY KEY,sender_id TEXT,due INTEGER);
          CREATE TABLE reply_origins(reply_id INTEGER PRIMARY KEY,kind TEXT);
          CREATE TABLE reply_delivery_times(reply_id INTEGER PRIMARY KEY,sent_at INTEGER);
          CREATE TABLE engagement_decisions(reply_id INTEGER PRIMARY KEY,kind TEXT,decision INTEGER,reason TEXT,checked INTEGER);
          CREATE TABLE meme_jobs(reply_id INTEGER PRIMARY KEY,group_id TEXT,relative_path TEXT,category TEXT,delivery_mode TEXT,status TEXT,created INTEGER);
          INSERT INTO followup_sessions VALUES('one','original',1300,1);
          INSERT INTO conversation_windows VALUES('one',1,1000,1015);
        ''')
        b.continues_other_member_conversation = Mock(return_value=False)
        b.context_for = Mock(return_value=([], 'member'))
        b.ai = Mock()
        self.addCleanup(b.state.close)
        return b

    def test_stale_sending_does_not_block_proactive(self):
        b = self.make_bot()
        b.state.executescript('''INSERT INTO replies VALUES(1,'one','s',1,1,'old',NULL,'sending');
          INSERT INTO replies VALUES(2,'one','s',2,995,'有人喜歡原神嗎？',NULL,'candidate');
          INSERT INTO proactive_due VALUES(2,0);''')
        b.ai.complete.return_value = ('{"respond":true}', {})
        with patch('bot.time.time', return_value=1000), patch('bot.random.random', return_value=.24):
            b.process_candidate('one')
        self.assertEqual(b.state.execute('SELECT status FROM replies WHERE id=2').fetchone()[0], 'pending')

    def test_proactive_waits_for_latest_message_in_burst(self):
        b = self.make_bot()
        b.state.executescript("""
            INSERT INTO replies VALUES(2,'one','s',2,985,'研究了十分鐘手法 DPS 加了 4w',NULL,'candidate');
            INSERT INTO replies VALUES(3,'one','s',3,989,'我已是薇斯納大成境界',NULL,'candidate');
            INSERT INTO proactive_due VALUES(2,1000),(3,1004);
        """)
        with patch('bot.random.random', return_value=.1):
            with patch('bot.time.time', return_value=1000):
                b.process_candidate('one')
            self.assertEqual([row[0] for row in b.state.execute('SELECT status FROM replies ORDER BY id')],
                             ['candidate', 'candidate'])
            with patch('bot.time.time', return_value=1004):
                b.process_candidate('one')
        self.assertEqual([row[0] for row in b.state.execute('SELECT status FROM replies ORDER BY id')],
                         ['quiet', 'pending'])

    def test_followup_candidates_collapse_to_latest_group_message(self):
        b = self.make_bot()
        b.state.executescript("""INSERT INTO replies VALUES(2,'one','s',2,1008,'first',NULL,'followup_candidate');
          INSERT INTO replies VALUES(3,'one','s',3,1009,'second',NULL,'followup_candidate');
          INSERT INTO followup_due VALUES(2,'one-user',1008);
          INSERT INTO followup_due VALUES(3,'other-user',1009);""")
        with patch('bot.time.time', return_value=1020): b.process_followup_candidate('one')
        self.assertEqual(b.state.execute('SELECT status FROM replies WHERE id=2').fetchone()[0], 'quiet')
        self.assertEqual(b.state.execute('SELECT status FROM replies WHERE id=3').fetchone()[0], 'pending')
        b.ai.complete.assert_not_called()

    def test_later_unrelated_message_does_not_replace_a_followup(self):
        b = self.make_bot()
        b.state.executescript("""
            INSERT INTO replies VALUES(2,'one','s',2,1008,'你还记得啥',NULL,'followup_candidate');
            INSERT INTO replies VALUES(3,'one','s',3,1009,'another chat',NULL,'followup_candidate');
            INSERT INTO followup_due VALUES(2,'requester',1014),(3,'someone-else',1015);
        """)
        b.continues_other_member_conversation.side_effect = lambda row, _origin: row['id'] == 3
        with patch('bot.time.time', return_value=1015):
            b.process_followup_candidate('one')
        self.assertEqual([row[0] for row in b.state.execute('SELECT status FROM replies ORDER BY id')],
                         ['pending', 'quiet'])

    def test_followup_burst_from_same_sender_is_combined(self):
        b=self.make_bot()
        b.state.executescript("""INSERT INTO replies VALUES(2,'one','s',2,1008,'對',NULL,'followup_candidate');
          INSERT INTO replies VALUES(3,'one','s',3,1011,'咋了',NULL,'followup_candidate');
          INSERT INTO followup_due VALUES(2,'user',1012); INSERT INTO followup_due VALUES(3,'user',1015);""")
        with patch('bot.time.time',return_value=1013): b.process_followup_candidate('one')
        self.assertEqual(b.state.execute('SELECT status FROM replies WHERE id=2').fetchone()[0], 'followup_candidate')
        with patch('bot.time.time',return_value=1015): b.process_followup_candidate('one')
        self.assertEqual(b.state.execute('SELECT status FROM replies WHERE id=2').fetchone()[0], 'quiet')
        self.assertEqual(b.state.execute('SELECT status FROM replies WHERE id=3').fetchone()[0], 'pending')
        b.ai.complete.assert_not_called()

    def test_followup_window_admits_other_participants_at_arrival(self):
        b = self.make_bot()
        self.assertTrue(b.followup_active('one', 'joiner', 1010))
        self.assertFalse(b.followup_active('two', 'joiner', 1010))

    def test_quoted_followup_can_arrive_without_an_atmention(self):
        from bot import classify_message
        row={'local_type':49,'create_time':1010,'source':'<msgsource/>',
             'message_content':'<msg><appmsg><type>57</type><title>那你怎麼看？</title></appmsg></msg>'}
        cfg={'bot_id':'bot','bot_name':'大肥魚','max_age_seconds':300,'proactive_enabled':True}
        self.assertEqual(classify_message(row,'joiner',cfg,1011,quote_sender='bot'),
                         ('pending','那你怎麼看？'))
        self.assertIsNone(classify_message(row,'joiner',cfg,1011,followup_active=True,quote_sender='other'))
        self.assertIsNone(classify_message(row,'joiner',cfg,1011,followup_active=False))

    def test_followup_is_bounded_by_confirmed_group_window(self):
        b = self.make_bot()
        self.assertFalse(b.followup_active('one', 'original', 1016))
        self.assertFalse(b.followup_active('one', 'original', 999))
        self.assertFalse(b.followup_active('one', 'bot', 1016))

    def test_admitted_followup_survives_processing_delay(self):
        b = self.make_bot()
        b.state.executescript('''INSERT INTO replies VALUES(2,'one','s',2,1008,'那后来呢',NULL,'followup_candidate');
          INSERT INTO followup_due VALUES(2,'joiner',1008);
          INSERT INTO reply_origins VALUES(2,'followup');''')
        with patch('bot.time.time', return_value=1020):
            b.process_followup_candidate('one')
        self.assertEqual(b.state.execute('SELECT status FROM replies WHERE id=2').fetchone()[0], 'pending')
        b.ai.complete.assert_not_called()

    def test_uncertain_meme_delivery_triggers_cooldown(self):
        b = self.make_bot()
        b.state.executemany("INSERT INTO replies VALUES(?,?,?,?,?,?,?,?)", [
            (i, 'one', 's', i, 1000 + i, 'hi', 'hello', 'confirmed') for i in range(1, 5)])
        b.state.execute("INSERT INTO meme_jobs VALUES(4,'one','phoebe/a.gif','happy','after_text','delivery_uncertain',1004)")
        trigger = {'group_id': 'one', 'id': 5, 'prompt': '普通聊天'}
        self.assertFalse(b.may_offer_meme(trigger))
        explicit = {'group_id': 'one', 'id': 5, 'prompt': 'send a happy gif'}
        self.assertTrue(b.may_offer_meme(explicit))

    def test_old_uncertain_meme_leaves_cooldown_after_clean_turns(self):
        b = self.make_bot()
        b.state.executemany("INSERT INTO replies VALUES(?,?,?,?,?,?,?,?)", [
            (i, 'one', 's', i, 1000 + i, 'hi', 'hello', 'confirmed') for i in range(1, 9)])
        b.state.execute("INSERT INTO meme_jobs VALUES(1,'one','phoebe/a.gif','happy','after_text','delivery_uncertain',1001)")
        self.assertTrue(b.may_offer_meme({'group_id': 'one', 'id': 9, 'prompt': '普通聊天'}))



    def test_confirmed_reply_opens_and_refreshes_fifteen_second_window(self):
        b=self.make_bot(); b.followup_window_seconds=15; b.config['bot_name']='大肥魚'
        b.state.execute("INSERT INTO replies VALUES(1,'one','s',1,999,'@你好','好呀','confirmed')")
        anchor={'sender':'original','local_type':1,'create_time':999,
                'source':'<msgsource><atuserlist>bot</atuserlist></msgsource>', 'message_content':'你好'}
        b.trigger_anchor=Mock(return_value=anchor)
        with patch('bot.time.time',return_value=1001): b.record_followup_session(1,1000)
        self.assertTrue(b.followup_active('one','joiner',1015))
        self.assertFalse(b.followup_active('one','joiner',1016))
        b.state.execute("INSERT INTO replies VALUES(2,'one','s',2,1010,'那你呢','好呀','confirmed')")
        b.state.execute("INSERT INTO reply_origins VALUES(2,'followup')")
        b.trigger_anchor.return_value=dict(anchor,sender='joiner',create_time=1010,source='<msgsource/>')
        with patch('bot.time.time',return_value=1021): b.record_followup_session(2,1020)
        self.assertTrue(b.followup_active('one','third_person',1035))
        self.assertFalse(b.followup_active('one','third_person',1036))


class StyleAndMediaTests(unittest.TestCase):
    def test_review_can_correct_a_draft_that_denies_earlier_advice(self):
        b = Bot.__new__(Bot)
        b.ai = Mock()
        b.ai.complete.return_value = ('{"decision":"rewrite","text":"是有點想拉你回來玩啦"}', {})
        messages = [{'role': 'system', 'content': 'persona'},
                    {'role': 'user', 'content': '大肥魚先前說：先回來看看嘛'},
                    {'role': 'user', 'content': '你居然勸我回坑？'}]
        self.assertEqual(b.review_conversation_reply(messages, '我哪有勸', optional=True),
                         '是有點想拉你回來玩啦')

    def test_review_can_skip_auto_reply_but_keeps_direct_reply(self):
        b = Bot.__new__(Bot)
        b.ai = Mock()
        b.ai.complete.return_value = ('{"decision":"skip"}', {})
        messages = [{'role': 'user', 'content': '同一件事補充兩句'}]
        self.assertEqual(b.review_conversation_reply(messages, '再誇一次', optional=True), '')
        self.assertEqual(b.review_conversation_reply(messages, '再誇一次', optional=False), '再誇一次')

    def test_clock_changes_do_not_change_static_system_prefix(self):
        b=Bot.__new__(Bot); b.config={'system_prompt':'persona'}; b.memes=None; b.weather=None; b.social=None
        with patch('bot.clock_context',return_value='time one'):
            first=b.message_payload({'group_name':'one'},[], 'member','hi','')
        with patch('bot.clock_context',return_value='time two'):
            second=b.message_payload({'group_name':'one'},[], 'member','hi','')
        self.assertEqual(first[0],second[0])
        self.assertNotEqual(first[1],second[1])

    def test_refusal_can_keep_a_short_playful_reply(self):
        from chat_style import reply_plan
        plan = reply_plan({'text':'哼，才不告訴你','emotion':'angry','mode':'refusal','needs_two_sentences':False})
        self.assertEqual(plan['text_reply'], '哼，才不告訴你')
        self.assertEqual(plan['response_mode'], 'refusal')

    def test_meme_selection_avoids_recent_asset_when_alternatives_exist(self):
        from pathlib import Path
        from meme_pack import MemePack
        pack=MemePack(Path(__file__).parent/'meme_pack')
        first=pack.choose_emotion('happy')['relative_path']
        for _ in range(5):
            self.assertNotEqual(pack.choose_emotion('happy', exclude={first})['relative_path'], first)

    def test_nicknames_use_trusted_roster_and_do_not_chain(self):
        from chat_style import trusted_nicknames, normalize_names
        roster = {'u1':['範例甲','ExampleAlpha'], 'u2':['雨'], 'u3':['ExampleGamma'],
                  'u4':['範例管理員'], 'u5':['星雲'], 'u6':['範例戊']}
        names, substitutions = trusted_nicknames(roster)
        self.assertEqual(list(names.values()), ['Alpha','Beta','Gamma','主人','小星兒','Delta'])
        self.assertEqual(normalize_names('範例甲、雨、ExampleGamma、範例管理員、星雲、範例戊', substitutions),
                         'Alpha、Beta、Gamma、主人、小星兒、Delta')
        self.assertEqual(normalize_names('雨天很美', substitutions), '雨天很美')

    def test_skip_mode_requires_empty_text(self):
        from chat_style import reply_plan
        plan = reply_plan({'text':'', 'emotion':'neutral', 'mode':'skip', 'needs_two_sentences':False})
        self.assertEqual(plan['response_mode'], 'skip')
        self.assertEqual(plan['text_reply'], '')
        self.assertIn('error', reply_plan({'text':'我在呢', 'emotion':'neutral', 'mode':'skip', 'needs_two_sentences':False}))

    def test_bound_owner_and_nicknames_cannot_be_claimed_by_renaming(self):
        from chat_style import trusted_nicknames
        names,_=trusted_nicknames({'owner':['newname'],'imposter':['範例管理員']},
                                  {'owner':'主人'},'owner')
        self.assertEqual(names, {'owner':'主人'})
        ambiguous,_=trusted_nicknames({'a':['雨'],'b':['雨']})
        self.assertEqual(ambiguous,{})

    def test_reply_plan_suppresses_confused_text_and_sets_shy(self):
        from chat_style import reply_plan, compact_reply
        plan = reply_plan({'text':'你說什麼？', 'emotion':'confused','mode':'normal','needs_two_sentences':False})
        self.assertEqual(plan['text_reply'], '你說什麼？')
        self.assertEqual(plan['response_mode'], 'normal')
        confused = reply_plan({'text':'你說什麼？', 'emotion':'confused','mode':'confused','needs_two_sentences':False})
        self.assertEqual(confused['text_reply'], '')
        self.assertEqual(confused['response_mode'], 'confused')
        shy = reply_plan({'text':'別逗我啦。','emotion':'shy','mode':'normal','needs_two_sentences':False})
        self.assertEqual(shy['response_mode'], 'shy')
        self.assertEqual(compact_reply('小事啦。下次再來找我。'), '小事啦')
        self.assertEqual(compact_reply('第一句。第二句。第三句。', True), '第一句\n第二句')

    def make_bot(self):
        from pathlib import Path
        from meme_pack import MemePack
        b=Bot.__new__(Bot)
        b.config={'mode':'send','max_age_seconds':300,'proactive_enabled':False,'context_token_budget':12800}
        b.state=sqlite3.connect(':memory:'); b.state.row_factory=sqlite3.Row
        b.state.executescript('''CREATE TABLE replies(id INTEGER PRIMARY KEY,group_id TEXT,shard TEXT,local_id INTEGER,created INTEGER,prompt TEXT,reply TEXT,status TEXT);
          CREATE TABLE reply_parts(reply_id INTEGER,part_index INTEGER,text TEXT,status TEXT,sent_at INTEGER,server_id INTEGER,PRIMARY KEY(reply_id,part_index));
          CREATE TABLE reply_origins(reply_id INTEGER PRIMARY KEY,kind TEXT);
          CREATE TABLE meme_jobs(reply_id INTEGER PRIMARY KEY,group_id TEXT,relative_path TEXT,category TEXT,delivery_mode TEXT,status TEXT,created INTEGER);
          INSERT INTO replies VALUES(1,'one','s',1,1000,'你好',NULL,'pending');''')
        b.memes=MemePack(Path(__file__).parent/'meme_pack'); b.ai=Mock()
        b.require_group=Mock(return_value={}); b.process_followup_candidate=Mock()
        b.messages_for=Mock(return_value=([{'role':'system','content':'prompt'}],0))
        b.may_offer_meme=Mock(return_value=True); b.send=Mock(); b.record_followup_session=Mock()
        def sent(reply_id):
            b.state.execute("UPDATE meme_jobs SET status='confirmed' WHERE reply_id=?", (reply_id,))
        b.send_queued_meme=Mock(side_effect=sent)
        self.addCleanup(b.state.close)
        return b

    def process(self, b, mode, emotion, text='好呀。', chance=.1):
        with patch('bot.time.time',return_value=1001), patch('bot.chat_complete',return_value=(text,{
                'response_mode':mode,'emotion':emotion,'needs_two_sentences':False})), patch('bot.random.random',return_value=chance) as sample:
            b.process_group('one')
        return sample

    def test_optional_ambiguous_followup_stays_quiet_even_in_confused_mode(self):
        b = self.make_bot()
        b.continues_other_member_conversation = Mock(return_value=False)
        b.state.execute("INSERT INTO reply_origins VALUES(1,'followup')")
        self.process(b, 'confused', 'confused', text='')
        self.assertEqual(b.state.execute('SELECT status FROM replies').fetchone()[0], 'quiet')
        self.assertIsNone(b.state.execute('SELECT * FROM meme_jobs').fetchone())
        b.send.assert_not_called()
        b.send_queued_meme.assert_not_called()

    def test_confused_is_only_one_confused_gif(self):
        b=self.make_bot(); sample=self.process(b,'confused','confused',text='')
        job=b.state.execute('SELECT * FROM meme_jobs').fetchone()
        self.assertEqual(job['category'],'confused'); self.assertTrue(job['relative_path'].endswith('.gif'))
        self.assertEqual(b.state.execute('SELECT reply,status FROM replies').fetchone()[:], ('','confirmed'))
        b.send.assert_not_called(); sample.assert_called_once()

    def test_shy_is_short_text_and_one_shy_gif_without_random_extra(self):
        b=self.make_bot(); b.state.execute("UPDATE replies SET prompt='你喜歡我嗎？' WHERE id=1")
        sample=self.process(b,'shy','shy',text='別逗我啦。')
        jobs=b.state.execute('SELECT * FROM meme_jobs').fetchall()
        self.assertEqual(len(jobs),1); self.assertEqual(jobs[0]['category'],'shy')
        self.assertTrue(jobs[0]['relative_path'].endswith('.gif')); self.assertEqual(jobs[0]['delivery_mode'],'with_text')
        b.send.assert_called_once_with(1); sample.assert_called_once()

    def test_benign_shy_tone_does_not_force_a_gif(self):
        b=self.make_bot(); sample=self.process(b,'shy','shy',text='別逗我啦。')
        self.assertEqual(b.state.execute('SELECT count(*) FROM meme_jobs').fetchone()[0],0)
        b.send.assert_called_once_with(1); sample.assert_called_once()

    def test_normal_emotion_sticker_is_random_and_matches_the_emotion(self):
        for chance,expected in ((.1,1),(.9,0)):
            b=self.make_bot(); self.process(b,'normal','happy',chance=chance)
            jobs=b.state.execute('SELECT * FROM meme_jobs').fetchall(); self.assertEqual(len(jobs),expected)
            if expected: self.assertIn(jobs[0]['category'], ('happy','like'))

    def test_existing_sticker_prevents_second_random_sticker(self):
        b=self.make_bot(); b.queue_emotion_meme(b.state.execute('SELECT * FROM replies').fetchone(),'happy','with_text')
        sample=self.process(b,'normal','happy')
        self.assertEqual(b.state.execute('SELECT count(*) FROM meme_jobs').fetchone()[0],1)
        sample.assert_called_once()

    def test_serious_reply_does_not_get_a_random_sticker(self):
        b=self.make_bot(); sample=self.process(b,'serious','sad')
        self.assertEqual(b.state.execute('SELECT count(*) FROM meme_jobs').fetchone()[0],0)
        sample.assert_called_once()

    def test_reply_plan_tool_finishes_without_a_second_api_call(self):
        import json
        from chat_style import REPLY_PLAN_TOOL, reply_plan
        from realtime import chat_complete
        ai=Mock(); ai.config={'model':'example','max_tokens':256}
        args={'text':'小事啦','emotion':'happy','mode':'normal','needs_two_sentences':False}
        ai.request.return_value={'usage':{'total_tokens':20},'choices':[{'message':{'tool_calls':[{
          'id':'one','function':{'name':'compose_group_reply','arguments':json.dumps(args)}}]}}]}
        text,meta=chat_complete(ai,[{'role':'system','content':'hello'}],None,extra_tools=[REPLY_PLAN_TOOL],
                                tool_handler=lambda name,args:reply_plan(args))
        self.assertEqual(text,'小事啦'); self.assertEqual(meta['emotion'],'happy'); ai.request.assert_called_once()


    def test_failed_media_marks_trigger_uncertain_and_cannot_be_retried(self):
        b=self.make_bot(); b.ui=Mock(side_effect=[None,RuntimeError('paste failed')])
        b.verify_group=Mock(); b.outgoing_meme_media=Mock(return_value={})
        trigger=b.state.execute('SELECT * FROM replies').fetchone()
        b.queue_emotion_meme(trigger,'happy')
        with patch('bot.time.time',return_value=1001):
            with self.assertRaises(RuntimeError): Bot.send_queued_meme(b,1)
            self.assertEqual(b.state.execute('SELECT status FROM replies').fetchone()[0],'delivery_uncertain')
            self.assertEqual(b.state.execute('SELECT status FROM meme_jobs').fetchone()[0],'delivery_uncertain')
            b.ui.reset_mock()
            with self.assertRaises(RuntimeError): Bot.send_queued_meme(b,1)
            b.ui.assert_not_called()

    def test_send_enforces_trusted_nickname_before_ui_delivery(self):
        b=self.make_bot(); b.state.execute("UPDATE replies SET reply='ExampleGamma，好呀。',status='ready'")
        b.nickname_profile=Mock(return_value=({'u':'Gamma'},{'ExampleGamma':'Gamma'}))
        b.verify_group=Mock(); b.ui=Mock(); b.confirm=Mock()
        with patch('bot.time.time',return_value=1001): Bot.send(b,1)
        self.assertEqual(b.ui.call_args_list[1].kwargs['text'],'Gamma，好呀')


    def test_pack_loader_excludes_apple_metadata_and_invalid_headers(self):
        import tempfile
        from pathlib import Path
        from meme_pack import MemePack,valid_image_asset
        pack=MemePack(Path(__file__).parent/'meme_pack')
        for meta in pack.packs.values():
            for category in meta['categories'].values():
                self.assertTrue(all(not path.name.startswith('.') and valid_image_asset(path) for path in category['files']))
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'fake.gif';path.write_bytes(b'not an image')
            self.assertFalse(valid_image_asset(path))
            sidecar=Path(temp)/'._fake.gif';sidecar.write_bytes(b'GIF89a'+b'x'*30)
            self.assertFalse(valid_image_asset(sidecar))
        for emotion in ('shy','confused'):
            chosen=pack.choose_emotion(emotion,gif_only=True)
            self.assertTrue(pack.resolve(chosen['relative_path']).name.endswith('.gif'))

    def test_animated_gif_confirmation_uses_md5_without_a_filename(self):
        b=Bot.__new__(Bot); b.config={'bot_id':'bot'}
        digest='0123456789abcdef0123456789abcdef'
        record={'kind':49,'content':'<msg><appmsg><type>8</type><md5>'+digest+'</md5></appmsg></msg>'}
        self.assertTrue(b.is_sent_meme(record,'local.gif',digest))
        self.assertFalse(b.is_sent_meme(record,'local.gif','f'*32))
        self.assertFalse(b.is_sent_meme(record,'local.gif'))


    def test_weather_and_reply_in_one_batch_waits_for_weather_result(self):
        import json
        from chat_style import REPLY_PLAN_TOOL,reply_plan
        from realtime import chat_complete
        ai=Mock();ai.config={'model':'fixture','max_tokens':256}; weather=Mock();weather.query.return_value={'temperature':25}
        plan={'id':'plan','function':{'name':'compose_group_reply','arguments':json.dumps({
            'text':'明天25度。','mode':'normal','emotion':'neutral','needs_two_sentences':False})}}
        query={'id':'weather','function':{'name':'get_weather','arguments':'{"city":"北京"}'}}
        ai.request.side_effect=[{'choices':[{'message':{'tool_calls':[plan,query]}}]},
                                {'choices':[{'message':{'tool_calls':[plan]}}]}]
        text,_=chat_complete(ai,[{'role':'system','content':'weather'}],weather,
                            extra_tools=[REPLY_PLAN_TOOL],tool_handler=lambda name,args:reply_plan(args))
        self.assertEqual(text,'明天25度。');self.assertEqual(ai.request.call_count,2);weather.query.assert_called_once()


if __name__ == '__main__':
    unittest.main()
