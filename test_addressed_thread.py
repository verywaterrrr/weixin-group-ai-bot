import unittest
from bot import continues_other_addressed_thread


def msg(sender, at=''):
    return {'sender': sender, 'source': '<msgsource><atuserlist>' + at + '</atuserlist></msgsource>'}


class AddressedThreadTests(unittest.TestCase):
    def test_other_member_mention_carries_to_short_followup(self):
        previous = [msg('owner'), msg('owner', 'friend')]
        self.assertTrue(continues_other_addressed_thread('owner', 'bot', previous))
        self.assertFalse(continues_other_addressed_thread('owner', 'bot', [msg('friend'), msg('owner', 'friend')]))
        self.assertFalse(continues_other_addressed_thread('owner', 'bot', [msg('owner', 'bot')]))
        self.assertFalse(continues_other_addressed_thread('owner', 'bot', [msg('owner', 'bot,friend')]))


if __name__ == '__main__':
    unittest.main()
