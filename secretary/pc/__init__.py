"""Basic commands on this PC for the owner (chat group "this PC"): look around it, open something, and small changes with a card.

`look.py` only reads, `change.py` holds the few changes, `typed.py` the short list of commands he may type.
Nothing here sees a model: `chat/pc_chat.py` lets the local model pick one action from his own words and code does the rest.
File names and results stay on this PC: they are never sent to Discord.
"""
