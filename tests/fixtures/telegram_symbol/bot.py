class Bot:
    def help_reply(self, message, owner_chat_ids):
        help_text = "/help /whoami"
        chat = message.get("chat") or {}
        if str(chat.get("id")) in owner_chat_ids:
            return help_text + " /allow /adduser /users /revoke"
        return help_text


UNCHANGED = True
