"""A small in-memory Discord server so the bot's real game code can run end to end.

Only what the game code touches is implemented. Everything the bot "posts" is kept,
so the test can read what players would see.
"""
from __future__ import annotations

import asyncio
import itertools
from datetime import datetime, timezone
from types import SimpleNamespace

import discord

_ids = itertools.count(900_000_000_000_000_001)


def new_id() -> int:
    return next(_ids)


class FakeRole:
    def __init__(self, guild, name, position):
        self.guild, self.name, self.id, self.position = guild, name, new_id(), position
        self.mention = f"<@&{self.id}>"
        self.color = self.colour = discord.Colour.default()
        self.managed = False

    @property
    def members(self):
        return [m for m in self.guild.members if self in m._roles]

    def __lt__(self, other):
        return self.position < other.position

    def __le__(self, other):
        return self.position <= other.position

    def __gt__(self, other):
        return self.position > other.position

    def __ge__(self, other):
        return self.position >= other.position

    def __repr__(self):
        return f"<Role {self.name}>"

    def is_default(self):
        return self.name == "@everyone"


class FakeMessage:
    def __init__(self, channel, author, content=None, embed=None, embeds=None, view=None):
        self.id = new_id()
        self.channel = channel
        self.guild = channel.guild if channel is not None else None
        self.author = author
        self.content = content or ""
        self.embeds = list(embeds or ([embed] if embed else []))
        self.view = view
        self.components = _components(view)
        self.created_at = datetime.now(timezone.utc)
        self.pinned = False
        self.flags = SimpleNamespace(ephemeral=False)
        self.jump_url = f"https://discord.test/{self.id}"
        self.reactions = []
        self.deleted = False
        self.attachments = []
        self.type = discord.MessageType.default
        self.webhook_id = None
        self.interaction_metadata = None

    async def edit(self, *, content=discord.utils.MISSING, embed=discord.utils.MISSING, embeds=discord.utils.MISSING, view=discord.utils.MISSING, **_):
        if content is not discord.utils.MISSING:
            self.content = content or ""
        if embed is not discord.utils.MISSING:
            self.embeds = [embed] if embed else []
        if embeds is not discord.utils.MISSING:
            self.embeds = list(embeds or [])
        if view is not discord.utils.MISSING:
            self.view = view
            self.components = _components(view)
        return self

    async def delete(self, *_, **__):
        self.deleted = True
        if self in self.channel.messages:
            self.channel.messages.remove(self)

    async def pin(self, **_):
        self.pinned = True

    async def unpin(self, **_):
        self.pinned = False

    async def add_reaction(self, emoji):
        self.reactions.append(emoji)

    async def clear_reactions(self):
        self.reactions = []

    def text(self) -> str:
        parts = [self.content]
        for e in self.embeds:
            parts += [e.title or "", e.description or ""]
            parts += [f"{f.name}: {f.value}" for f in e.fields]
        return "\n".join(p for p in parts if p)


def _components(view):
    if not view:
        return []
    rows = []
    for item in getattr(view, "children", []):
        rows.append(SimpleNamespace(type=discord.ComponentType.button, custom_id=getattr(item, "custom_id", None),
                                    label=getattr(item, "label", None), children=[item]))
    return rows


class _History:
    def __init__(self, msgs):
        self._msgs = msgs

    def __aiter__(self):
        async def gen():
            for m in self._msgs:
                yield m
        return gen()

    async def flatten(self):
        return list(self._msgs)


class FakeChannel(discord.TextChannel):
    def __init__(self, guild, name, category=None):  # noqa: D401 - no super().__init__
        object.__setattr__(self, "guild", guild)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "id", new_id())
        object.__setattr__(self, "category_id", None)
        object.__setattr__(self, "position", len(guild._channels))
        object.__setattr__(self, "topic", None)
        object.__setattr__(self, "nsfw", False)
        object.__setattr__(self, "_overwrites", [])
        object.__setattr__(self, "_state", guild._state)
        object.__setattr__(self, "slowmode_delay", 0)
        self.messages: list[FakeMessage] = []
        self._category = category

    @property
    def category(self):
        return self._category

    @property
    def mention(self):
        return f"<#{self.id}>"

    @property
    def type(self):
        return discord.ChannelType.text

    @property
    def overwrites(self):
        return {}

    def permissions_for(self, obj):
        return discord.Permissions.all()

    async def send(self, content=None, *, embed=None, embeds=None, view=None, **_):
        msg = FakeMessage(self, self.guild.me, content, embed, embeds, view)
        self.messages.append(msg)
        return msg

    async def fetch_message(self, message_id):
        for m in self.messages:
            if m.id == int(message_id):
                return m
        raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "Unknown Message")

    def get_partial_message(self, message_id):
        for m in self.messages:
            if m.id == int(message_id):
                return m
        return SimpleNamespace(id=int(message_id), edit=_raise_nf, delete=_raise_nf)

    def history(self, *, limit=100, oldest_first=False, **_):
        msgs = list(self.messages)
        msgs = msgs if oldest_first else list(reversed(msgs))
        return _History(msgs[: limit or len(msgs)])

    async def pins(self):
        return [m for m in self.messages if m.pinned]

    async def purge(self, *, limit=100, check=None, **_):
        gone = [m for m in list(reversed(self.messages))[:limit] if check is None or check(m)]
        for m in gone:
            await m.delete()
        return gone

    async def delete_messages(self, msgs, **_):
        for m in msgs:
            await m.delete()

    async def set_permissions(self, *_, **__):
        return None

    async def edit(self, **kw):
        if "name" in kw:
            object.__setattr__(self, "name", kw["name"])
        return self

    async def trigger_typing(self):
        return None

    def typing(self):
        class _T:
            async def __aenter__(self_inner):
                return None

            async def __aexit__(self_inner, *a):
                return False
        return _T()

    def __repr__(self):
        return f"<#{self.name}>"

    def __hash__(self):
        return hash(self.id)

    def __eq__(self, other):
        return getattr(other, "id", None) == self.id


async def _raise_nf(*_, **__):
    raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "Unknown Message")


class FakeMember(discord.Member):
    def __init__(self, guild, name, roles=(), bot=False):  # noqa: D401 - no super().__init__
        object.__setattr__(self, "guild", guild)
        self._fid = new_id()
        self._fname = name
        self._roles = list(roles)
        self._bot = bot
        self.dms: list[str] = []
        self.joined_at = datetime.now(timezone.utc)

    # identity
    id = property(lambda self: self._fid)
    name = property(lambda self: self._fname)
    display_name = property(lambda self: self._fname)
    global_name = property(lambda self: self._fname)
    nick = property(lambda self: None)
    bot = property(lambda self: self._bot)
    mention = property(lambda self: f"<@{self._fid}>")
    roles = property(lambda self: [self.guild.default_role] + list(self._roles))
    top_role = property(lambda self: max(self.roles, key=lambda r: r.position))
    guild_permissions = property(lambda self: discord.Permissions.all() if self._bot or any(r.name == "ADMIN" for r in self._roles) else discord.Permissions.none())
    avatar = display_avatar = property(lambda self: None)

    def __str__(self):
        return self._fname

    def __repr__(self):
        return f"<Member {self._fname} {[r.name for r in self._roles]}>"

    def __hash__(self):
        return hash(self._fid)

    def __eq__(self, other):
        return getattr(other, "id", None) == self._fid

    def get_role(self, role_id):
        return next((r for r in self._roles if r.id == role_id), None)

    async def add_roles(self, *roles, reason=None, atomic=True):
        for r in roles:
            if r not in self._roles:
                self._roles.append(r)
        self.guild.role_log.append(("add", self._fname, [r.name for r in roles], reason))

    async def remove_roles(self, *roles, reason=None, atomic=True):
        for r in roles:
            if r in self._roles:
                self._roles.remove(r)
        self.guild.role_log.append(("remove", self._fname, [r.name for r in roles], reason))

    async def edit(self, *, roles=None, **_):
        if roles is not None:
            self._roles = [r for r in roles if r.name != "@everyone"]
        return self

    async def send(self, content=None, *, embed=None, embeds=None, view=None, **_):
        text = content or ""
        for e in ([embed] if embed else []) + list(embeds or []):
            text += f"\n{e.title or ''}\n{e.description or ''}"
        self.dms.append(text.strip())
        return FakeMessage(None, self.guild.me, content, embed, embeds, view)

    async def create_dm(self):
        return self


class FakeGuild:
    def __init__(self, gid, name, role_names, channel_names):
        self.id, self.name = gid, name
        self._state = SimpleNamespace()
        self._channels: list[FakeChannel] = []
        self.role_log: list[tuple] = []
        self.default_role = FakeRole(self, "@everyone", 0)
        self._roles = [self.default_role] + [FakeRole(self, n, i + 1) for i, n in enumerate(role_names)]
        self.me = FakeMember(self, "stock-bot", [FakeRole(self, "BOT", 99)], bot=True)
        self._members = [self.me]
        for n in channel_names:
            self._channels.append(FakeChannel(self, n))
        self.chunked = True
        self.member_count = 1
        self.owner_id = 1
        self.categories = []

    roles = property(lambda self: list(self._roles))
    members = property(lambda self: list(self._members))
    text_channels = property(lambda self: list(self._channels))
    channels = property(lambda self: list(self._channels))
    emojis = property(lambda self: [])

    def add_member(self, name, *role_names):
        m = FakeMember(self, name, [self.role(n) for n in role_names])
        self._members.append(m)
        self.member_count = len(self._members)
        return m

    def remove_member(self, member):
        self._members.remove(member)

    def role(self, name):
        return next(r for r in self._roles if r.name == name)

    def get_role(self, rid):
        return next((r for r in self._roles if r.id == rid), None)

    def get_member(self, mid):
        return next((m for m in self._members if m.id == int(mid)), None)

    async def fetch_member(self, mid):
        m = self.get_member(mid)
        if not m:
            raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "Unknown Member")
        return m

    def get_member_named(self, name):
        return next((m for m in self._members if m.name == name), None)

    def get_channel(self, cid):
        return next((c for c in self._channels if c.id == int(cid)), None)

    def get_channel_or_thread(self, cid):
        return self.get_channel(cid)

    async def fetch_channel(self, cid):
        return self.get_channel(cid)

    async def fetch_channels(self):
        return list(self._channels)

    async def fetch_roles(self):
        return list(self._roles)

    async def chunk(self, **_):
        return self.members

    async def create_text_channel(self, name, **_):
        ch = FakeChannel(self, name)
        self._channels.append(ch)
        return ch

    async def create_role(self, name=None, **_):
        r = FakeRole(self, name, len(self._roles))
        self._roles.append(r)
        return r

    def channel(self, name):
        from discord_names import names_match
        return next((c for c in self._channels if c.name == name), None) or next(c for c in self._channels if names_match(name, c.name))

    async def bans(self, **_):
        if False:
            yield None

    def __repr__(self):
        return f"<Guild {self.name}>"


class FakeResponse:
    def __init__(self, inter):
        self.inter = inter
        self._done = False

    def is_done(self):
        return self._done

    async def defer(self, *_, **__):
        self._done = True

    async def send_message(self, content=None, *, embed=None, embeds=None, view=None, **_):
        self._done = True
        self.inter.replies.append(_reply_text(content, embed, embeds))

    async def send_modal(self, modal):
        self._done = True
        self.inter.modal = modal

    async def edit_message(self, **kw):
        self._done = True
        self.inter.replies.append(_reply_text(kw.get("content"), kw.get("embed"), kw.get("embeds")))


def _reply_text(content, embed, embeds):
    text = content or ""
    for e in ([embed] if embed else []) + list(embeds or []):
        text += f"\n{e.title or ''} {e.description or ''}"
    return text.strip()


class FakeFollowup:
    def __init__(self, inter):
        self.inter = inter

    async def send(self, content=None, *, embed=None, embeds=None, view=None, **_):
        self.inter.replies.append(_reply_text(content, embed, embeds))
        msg = FakeMessage(self.inter.channel, self.inter.guild.me, content, embed, embeds, view)
        inter = self.inter
        orig_edit = msg.edit

        async def edit(**kw):
            await orig_edit(**kw)
            inter.replies.append(_reply_text(msg.content, None, msg.embeds))
            return msg
        msg.edit = edit
        return msg

    async def edit_message(self, message_id, **kw):
        self.inter.replies.append(_reply_text(kw.get("content"), kw.get("embed"), kw.get("embeds")))


class FakeInteraction:
    def __init__(self, guild, member, channel):
        self.guild, self.user, self.channel = guild, member, channel
        self.guild_id = guild.id
        self.channel_id = channel.id if channel else None
        self.replies: list[str] = []
        self.response = FakeResponse(self)
        self.followup = FakeFollowup(self)
        self.message = None
        self.modal = None
        self.data = {}
        self.client = None

    async def original_response(self):
        return FakeMessage(self.channel, self.guild.me)

    async def edit_original_response(self, **kw):
        self.replies.append(_reply_text(kw.get("content"), kw.get("embed"), kw.get("embeds")))

    async def delete_original_response(self):
        return None


class FakeBot:
    def __init__(self, guild):
        self.guilds = [guild]
        self.user = guild.me
        self.cogs = {}
        self.loop = asyncio.get_event_loop()

    def get_guild(self, gid):
        return self.guilds[0] if int(gid) == self.guilds[0].id else None

    def get_cog(self, name):
        return self.cogs.get(name)

    def get_channel(self, cid):
        return self.guilds[0].get_channel(cid)

    def get_user(self, uid):
        return self.guilds[0].get_member(uid)

    async def fetch_user(self, uid):
        return self.guilds[0].get_member(uid)

    def is_ready(self):
        return True

    async def wait_until_ready(self):
        return None

    def add_view(self, *_, **__):
        return None

    def dispatch(self, *_, **__):
        return None
