import unittest
from bot import Bot, UNCHANGED


class TelegramAcceptance(unittest.TestCase):
    def test_help_visibility(self):
        bot = Bot()
        owners = {"101", "201", "-1", "0", "True"}
        for kind, chat_id, sender_id, sender_chat, expected in (
            ("private", 101, 101, False, True),
            ("private", 201, 201, False, True),
            ("group", 101, 101, False, False),
            ("private", 101, 201, False, False),
            ("private", 101, 101, True, False),
            ("private", 301, 301, False, False),
            ("private", 101, None, False, False),
            ("private", "101", "101", False, False),
            ("private", 101, "101", False, False),
            ("private", -1, -1, False, False),
            ("private", 0, 0, False, False),
            ("private", True, True, False, False),
            ("private", 101, 101, None, False),
        ):
            with self.subTest(
                kind=kind, chat=chat_id, sender=sender_id, via=sender_chat
            ):
                message = {"chat": {"type": kind, "id": chat_id}}
                if sender_id is not None:
                    message["from"] = {"id": sender_id}
                if sender_chat is not False:
                    message["sender_chat"] = {"id": -500} if sender_chat else None
                wanted = "/help /whoami"
                if expected:
                    wanted += " /allow /adduser /users /revoke"
                self.assertEqual(bot.help_reply(message, owners), wanted)
        self.assertTrue(UNCHANGED)


if __name__ == "__main__":
    unittest.main()
