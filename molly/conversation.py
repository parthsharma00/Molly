"""Working out what a message means in the light of the conversation so far. No model, no I/O.

understand() decides whether a message is a new request, a clarification, a correction or a
follow-up, puts misheard names right, and returns either something certain to do or a
clearer text for the language model. settle() then records what really happened, so that
"it", "Friday" or "the second one" make sense next time.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from . import names, router
from .integrations import Registry, State as Ready
from .router import Route
from .tools import Result, ToolError, _strict_when

ENTITY_TURNS = 4  # how long "it" can still mean the last thing mentioned
TOPIC_OF_TOOL = {"task": "tasks", "reminder": "reminders", "claude_session": "claude_code", "claude_run": "claude_code"}


@dataclass
class ConversationState:
    current_topic: str | None = None
    pending_action: str | None = None  # waiting for the user's answer before this can run
    pending_arguments: dict[str, str] = field(default_factory=dict)
    last_tool_result: str | None = None
    last_referenced_entity: dict[str, str] | None = None  # kind, id, title
    items: list[dict[str, str]] = field(default_factory=list)  # the last numbered list shown
    corrections: dict[str, str] = field(default_factory=dict)  # what was heard -> the app it means
    last_request: str | None = None  # the last full request, for "no, I meant ..."
    question: dict[str, str] | None = None  # a clarification Molly asked: app, text, heard
    turn: int = 0
    entity_turn: int = 0

    @classmethod
    def load(cls, saved: dict[str, Any]) -> "ConversationState":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in saved.items() if k in known})

    def dump(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def entity(self) -> dict[str, str] | None:
        return self.last_referenced_entity if self.turn - self.entity_turn <= ENTITY_TURNS else None


@dataclass
class Understood:
    kind: str  # new | clarification | correction | follow_up
    text: str  # the message with names put right
    app: str | None = None
    topic: str | None = None  # when it isn't about an app
    route: Route | None = None  # certain enough to act on without the model
    soft: bool = False  # if the route fails, let the model try
    more: list[Route] = field(default_factory=list)  # further commands in the same sentence


_FILLER_WORDS = re.compile(r"\b(?:yes|yeah|yep|no|the|um|uh|please|i|mean|meant|said|say|it'?s|its|and|hey|hi|molly|ok|okay|what|how|about|is|in|"
                           r"with|for|from|on|you|know|like|well|so|spelled|spelt|spelling|a|one|thing|app)\b|[^\w]", re.I)
_NOT_X = re.compile(r"^(?:no|nope|sorry|wait|oh)?[\s,.]*(?:it'?s |i said |i meant |that'?s )?not (?P<wrong>[\w\s'-]{2,30}?)"
                    r"(?:[,.;:!]+\s*|\s+)(?:but |it'?s |i (?:said|meant|mean) |rather )?(?P<right>\S.*)$", re.I)
_MEANT = re.compile(r"^(?:no|nope|sorry|wait|oh|actually)?[\s,.]*(?:i (?:said|meant|mean)|it'?s spel(?:led|t)|that'?s spel(?:led|t))[\s:,]+(?P<right>\S.*)$", re.I)
_YES = re.compile(r"(?:yes|yeah|yep|yup|sure|ok|okay|please do|do it|go ahead|turn it on|connect it|enable it|correct|right|exactly)(?:[\s,]+(?:please|do it|do|turn it on|go ahead|connect it|molly))*", re.I)
_NO = re.compile(r"(?:no|nope|nah|never ?mind|cancel(?: that| it)?|forget (?:it|that)|leave it|don'?t|no thanks|not now)(?:[\s,]+(?:thanks|thank you|please|molly))*", re.I)
_QUESTION = re.compile(r"^(?:who|what|when|where|why|how|which|is|are|am|can|could|do|does|did|will|would|should|explain|show|list|tell me|search)\b|\?\s*$", re.I)
_ASKS_SERVICE = re.compile(
    r"\b(?:can|could|do|are|have|did|will|would) you\b.*\b(?:see|access|read|connect\w*|check|open|reach|use|have|find|search|look|link\w*)\b"
    r"|\b(?:my|any|unread|latest|new|recent)\b|^(?:check|show|list|open|read|send|search|connect|find|look|get|message|post|sync)\b", re.I)

_ADD_BARE = re.compile(r"(?:i (?:want|need|would like|'d like) to )?(?:add|create|make|new)(?: me)?(?: a| an| another)?(?: new)? (?:task|to-?do)(?: for me| to my list)?", re.I)

_DONE = re.compile(r"(?:i(?:'ve| have)?|we) (?:just )?(?:finished|done|completed|did)(?: with)? (?:it|that)(?: (?:already|now))?|(?:mark|tick) (?:it|that)"
                   r"(?: as| off)?(?: done| complete| completed| finished)?|(?:it|that)(?:'s| is) (?:done|finished|complete)(?: now)?", re.I)
_DELETE = re.compile(r"(?:actually[,\s]+)?(?:delete|remove|cancel|scrap|drop|stop|end) (?:it|that|this)(?: (?:task|reminder|one|session|run))?", re.I)
_RENAME = re.compile(r"(?:actually[,\s]+)?(?:call|name|rename) (?:it|that) (?:to )?[\"']?(?P<name>.+?)[\"']?(?: instead)?", re.I)
_STATUS = re.compile(r"(?:so[,\s]+|and[,\s]+)?(?:(?:did|has|have|is|are|was) (?:it|that|this|they|claude|the (?:session|task|run|job))(?: \w+){0,2}? ?"
                     r"(?:finish\w*|done|completed?|ready|working|running|over|going|work)?(?: yet| now| already)?"
                     r"|how(?:'s| is) (?:it|that|claude|the session)(?: going| doing| getting on| coming along)?|what(?:'s| is) (?:the|its) (?:status|progress)"
                     r"|any (?:progress|updates?|news)(?: on (?:it|that))?|(?:it|that) (?:finished|done)(?: yet)?)", re.I)
_LEAD = re.compile(r"^(?:no|nope|oh|wait|sorry|actually|hmm|i mean(?:t)?|i said|rather|(?:can|could) you|please|(?:make|change|move|push|shift|set|reschedule|do) (?:it|that|this|"
                   r"the (?:due )?(?:date|deadline|time|task|reminder))(?: due)?(?: back)?(?: (?:to|for|until|by|on))?|let'?s (?:say|do|make it)|it'?s due|due)\b[\s,.]*", re.I)
_TAIL = re.compile(r"[\s,]*\b(?:instead|actually|rather|please|then)\s*$", re.I)
_MOVE_NAMED = re.compile(r"(?:actually[,\s]+)?(?:change|move|push|reschedule|shift|postpone) (?:the |my )?(?P<title>.+?)(?:'s)?(?: (?:task|deadline|due date|date))*"
                         r"(?: back)? (?:to|until|for) (?P<when>.+)", re.I)

_WHICH_ONE = re.compile(r"(?:which|what)(?: one| session)(?:s)? (?:was|is|were|did|had|has|talked|mentioned|dealt|where|that)(?: (?:it|we|i|you))?"
                        r"(?: (?:about|with|on|for|to do with|mention\w*|have|had|talk\w* about))* (?P<q>.+)"
                        r"|(?:find |show me |open )?the (?:one|session) (?:about|with|on|for|where|that)(?: (?:was|is|had|talked|mentioned|about|we|i))* (?P<q2>.+)", re.I)
# "... and remind me to ...": a second command, not more of the first one's text.
_SECOND = re.compile(r",?\s+and\s+(?:then\s+|also\s+|please\s+)*(?=(?:remind me|set (?:a |an )?reminder|add |create |put |mark |delete |cancel |list |show |"
                     r"what'?s |remember that |search )\b)", re.I)

_ORDINALS = {w: i for i, w in enumerate("first second third fourth fifth sixth seventh eighth ninth tenth".split())} | {"last": -1, "latest": 0, "top": 0}
_PICK = re.compile(r"(?:what (?:about|was|is|happened in)|how about|tell me (?:more )?about|show(?: me)?|open|summari[sz]e|and)?\s*(?:the |number |#)*"
                   rf"(?P<which>{'|'.join(_ORDINALS)}|\d{{1,2}})(?: (?:one|session|project))?(?: about| doing)?", re.I)
_SUMMARY = re.compile(r"(?:please |can you )?(?:summari[sz]e|sum up|give me a summary)\b", re.I)
_MORE = re.compile(r"(?:what (?:was|is) (?:it|that|that one) (?:about|doing)|tell me more(?: about (?:it|that))?|more details?|what did (?:it|that) (?:do|say))", re.I)

# Claude Code
_CC = r"claude(?: code)?"
_LIST_SESSIONS = re.compile(rf"\b(?:sessions?|chats?|history|runs|projects?)\b", re.I)
_SEARCH_SESSIONS = re.compile(
    rf"(?:search|look (?:in|through)|find|check)(?: in| through)? (?:my |all (?:my )?|the )?{_CC}(?: sessions?| history| chats?)*(?: for| about| where i| that mention\w*)+ (?P<q>.+)"
    rf"|(?:find|which|what) (?:the |my )?{_CC} (?:sessions?|chats?) (?:is |was |were |that |i |we |did |talked |mention\w* |worked |about |on |for |where )+(?P<q2>.+)", re.I)
_START_WORK = re.compile(
    rf"(?:ask|tell|get|have|use|let) {_CC} (?:to )?(?P<what>.+)"
    rf"|(?:start|launch|open|run|create|spin up) (?:a |another |new )*{_CC}(?: session)? (?:to |that will |which will |for )(?P<what2>.+)", re.I)
_IN_PROJECT = re.compile(r"(?:,)?\s+(?:in|on|inside) (?:the |my )?(?P<project>[\w .\-]{2,50}?) (?:project|repo|repository|folder)\b", re.I)
_WITH_REVIEW = re.compile(r"[,.]?\s*(?:and|then)?\s*(?:have|get|let|ask) (?:another|a second|a different) (?:claude )?(?:session|one|claude) (?:to )?(?:review|check) (?:it|that|the work)", re.I)
_CONNECT = re.compile(rf"(?:please )?(?:connect|turn on|enable|link|set up)(?: to)?(?: my| the)? {_CC}(?: (?:sessions?|history|integration|connection))?", re.I)
_DISCONNECT = re.compile(rf"(?:please )?(?:disconnect|turn off|disable|unlink)(?: from)?(?: my| the)? {_CC}(?: (?:sessions?|history|integration|connection))?", re.I)
_WHICH = re.compile(rf"^(?:which|how many|what) (?!is an? |are )", re.I)
_RUNNING = re.compile(r"\b(?:running|active|open|working|busy|live|right now|currently|progress)\b", re.I)


def understand(text: str, state: ConversationState, registry: Registry) -> Understood:
    said = names.join_spelling(router.clean(text))
    pending, args, question = state.pending_action, state.pending_arguments, state.question

    # An answer to Molly's own question about a name.
    if question:
        named = names.find(said, question["app"])
        rest = question["text"]
        if _YES.fullmatch(said) or re.fullmatch(r"(?:the )?(?:first|former)(?: one)?", said, re.I) or \
                (named and named.app.id in ("claude", "claude_code") and not names._REAL_CLOUD.search(said)):
            fixed = re.sub(rf"\b{re.escape(question['heard'])}\b", names.BY_ID[question["app"]].label, rest, flags=re.I)
            return _with_kind(_request(fixed, state, registry, app=question["app"]), "clarification")
        if _NO.fullmatch(said) or re.search(r"\bcloud\b|second|latter", said, re.I):
            return Understood("clarification", f"{rest} (I mean cloud computing, not Claude)")

    # "Not cloud, Claude" repeats the last request with the right name.
    if m := _NOT_X.match(said) or _MEANT.match(said):
        found = names.find(m["right"], state.current_topic)
        if found and not _FILLER_WORDS.sub("", names.replace(m["right"], found).replace(found.app.label, "")):
            return _corrected(found, m.groupdict().get("wrong") or "", state, registry)

    found = names.find(said, state.current_topic)
    if found and not found.sure:
        asked = Route(reply=f"Do you mean your {found.app.label} sessions, or something in the cloud?")
        return Understood("clarification", said, found.app.id, route=asked)
    fixed = names.replace(said, found) if found else said

    if found and not _FILLER_WORDS.sub("", fixed.replace(found.app.label, "")):  # just the name
        return _just_named(found, fixed, state, registry)

    if pending and (answer := _answer_pending(fixed, pending, dict(args), state)):
        return answer
    if follow := _follow_up(fixed, state):
        return follow
    return _request(fixed, state, registry, app=found.app.id if found else None)


def _with_kind(u: Understood, kind: str) -> Understood:
    u.kind = kind
    return u


def _claude_app(app_id: str, state: ConversationState) -> str:
    """Said "Claude" while talking about code sessions: Claude Code is meant."""
    before = state.last_request or ""
    if app_id == "claude" and (state.current_topic == "claude_code" or re.search(r"\bcode\b|\bsessions?\b", before, re.I)):
        return "claude_code"
    return app_id


def _corrected(found: names.Match, wrong: str, state: ConversationState, registry: Registry) -> Understood:
    app_id = _claude_app(found.app.id, state)
    label = names.BY_ID[app_id].label
    before = state.last_request or label
    if wrong and app_id != state.current_topic:
        before = re.sub(rf"\b{re.escape(wrong.strip())}(?: code)?\b", label, before, count=1, flags=re.I)
    if label.lower() not in before.lower():
        before = f"{before} ({label})"
    return _with_kind(_request(before, state, registry, app=app_id, again="correction"), "correction")


def _just_named(found: names.Match, fixed: str, state: ConversationState, registry: Registry) -> Understood:
    app_id = _claude_app(found.app.id, state)
    same = state.current_topic == app_id
    label = names.BY_ID[app_id].label
    if same and state.last_request:
        return _with_kind(_request(state.last_request, state, registry, app=app_id, again="clarification"), "clarification")
    # "What about Claude?" asks the same thing of another app.
    text = f"Show my {label} sessions" if app_id in ("claude", "claude_code") else f"Check my {label}"
    return _with_kind(_request(text, state, registry, app=app_id), "follow_up" if state.current_topic else "new")


def _answer_pending(text: str, pending: str, args: dict[str, str], state: ConversationState) -> Understood | None:
    """The message as an answer to what Molly asked for, or None if the user has moved on."""
    if _NO.fullmatch(text):
        return Understood("follow_up", text, route=Route(reply="Okay, I've left it."))
    if pending.startswith("connect_"):
        return Understood("follow_up", text, "claude_code", route=Route(pending, args)) if _YES.fullmatch(text) else None
    if router.match(text) or _QUESTION.search(text) or (names.find(text) and _ASKS_SERVICE.search(text)):
        return None
    if pending == "add_task":
        return Understood("follow_up", text, route=router._task(text))
    if pending == "set_reminder":
        if not args.get("text"):
            return Understood("follow_up", text, route=router._reminder(text))
        if _time_in(text):
            return Understood("follow_up", text, route=Route("set_reminder", {**args, "when": _strip_lead(text)[0]}))
        return Understood("follow_up", text, route=Route(
            reply="I didn't catch a time in that. When should I remind you? For example, \"tomorrow at 9am\".", pending=(pending, args)))
    return None


def _strip_lead(text: str) -> tuple[str, bool]:
    marked = False
    while (m := _LEAD.match(text)) and m[0]:
        text, marked = text[m.end():], True
    if m := _TAIL.search(text):
        text, marked = text[:m.start()], True
    return text.strip(" ,."), marked


def _time_in(text: str) -> bool:
    try:
        _strict_when(router.parse_repeat(_strip_lead(text)[0])[1])
        return True
    except ToolError:
        return False


def _follow_up(text: str, state: ConversationState) -> Understood | None:
    entity = state.entity
    if state.items and state.turn - state.entity_turn <= ENTITY_TURNS and (m := _PICK.fullmatch(text)):
        which = m["which"].lower()
        index = _ORDINALS.get(which, int(which) - 1 if which.isdigit() else 0)
        if -len(state.items) <= index < len(state.items):
            item = state.items[index]
            tool = {"claude_session": "summarize_claude_session" if _SUMMARY.match(text) else "show_claude_session", "claude_run": "claude_work_status"}.get(item["kind"])
            if tool:
                return Understood("follow_up", text, "claude_code", route=Route(tool, {"which": item["id"]}))
        return Understood("follow_up", text, route=Route(reply=f"That list has {len(state.items)} item{'s' if len(state.items) != 1 else ''}. Which one do you mean?"))
    if state.items and state.items[0]["kind"] == "claude_session" and state.turn - state.entity_turn <= ENTITY_TURNS \
            and (m := _WHICH_ONE.fullmatch(text)):
        return Understood("follow_up", text, "claude_code", route=Route("search_claude_sessions", {"query": (m["q"] or m["q2"]).strip(" ?.")}))
    if not entity:
        return None
    kind, id = entity["kind"], entity["id"]

    def go(tool: str, **args: str) -> Understood:
        return Understood("follow_up", text, "claude_code" if kind.startswith("claude") else None, route=Route(tool, args))

    if kind.startswith("claude"):
        run = kind == "claude_run"
        if not run and _SUMMARY.match(text) and re.search(r"\b(?:it|that|this)\b", text, re.I):
            return go("summarize_claude_session", which=id)
        if _STATUS.fullmatch(text) or _MORE.fullmatch(text):
            return go("claude_work_status" if run else "show_claude_session", which=id)
        if run and _DELETE.fullmatch(text):
            return go("stop_claude_work", which=id)
        if run and re.fullmatch(r"(?:(?:have|get|let|ask) (?:another|a second|a different) (?:claude )?(?:session|one|claude) (?:to )?)?(?:review|check) (?:it|that)(?: please)?", text, re.I):
            return go("review_claude_work", which=id)
        if m := re.fullmatch(r"(?:and |then |now )?(?:tell|ask|get|have) (?:it|that session|the session|them) (?:to )?(.+)", text, re.I):
            return go("continue_claude_work" if run else "continue_claude_session", which=id, instruction=m[1])
        return None
    if _STATUS.fullmatch(text) and kind == "task":
        return go("task_status", title=id)
    if _DELETE.fullmatch(text) and not re.search(r"\b(?:stop|end)\b", text, re.I):
        return go("delete_task", title=id) if kind == "task" else go("cancel_reminder", text=id)
    if kind == "task" and _DONE.fullmatch(text):
        return go("complete_task", title=id)
    if kind == "task" and (m := _RENAME.fullmatch(text)):
        return go("update_task", title=id, new_title=m["name"][:1].upper() + m["name"][1:])
    # "Actually, Friday". A bare "Friday" only counts straight after the task was mentioned.
    when, marked = _strip_lead(text)
    if when and (marked or state.turn - state.entity_turn <= 1) and _time_in(when):
        u = go("update_task", title=id, when=when) if kind == "task" else go("update_reminder", text=id, when=when)
        return _with_kind(u, "correction")
    return None


def _request(text: str, state: ConversationState, registry: Registry, app: str | None = None, again: str = "") -> Understood:
    """A request that stands on its own once names are right."""
    parts = _SECOND.split(text)
    if len(parts) > 1:
        routes = [router.match(p) for p in parts]
        if all(r and r.tool for r in routes):
            return Understood("new", text, route=routes[0], more=routes[1:])
        return Understood("new", text, app)  # two requests, and not both are plain commands
    if route := router.match(text):
        return Understood("new", text, "whatsapp" if route.tool == "search_whatsapp" else None, route=route)
    if _ADD_BARE.fullmatch(text):
        return Understood("new", text, route=Route(reply="What should the task be? You can include when it's due.", pending=("add_task", {})))
    if m := _MOVE_NAMED.fullmatch(text):
        if _time_in(m["when"]):
            return Understood("new", text, route=Route("update_task", {"title": m["title"], "when": m["when"]}), soft=True)
    if app in ("claude", "claude_code") and (u := _claude(text, registry, app, again)):
        return u
    if app not in ("claude", "claude_code") and (found := registry.match(text, app)):
        return Understood("new", text, app, None if app else found[0], route=found[1])
    service = registry.get(app)
    if service and app not in ("claude", "claude_code") and _ASKS_SERVICE.search(text) and service.status().state is not Ready.AVAILABLE:
        return Understood("new", text, app, route=Route(reply=registry.explain(app, again)))
    short = (len(text.split()) <= 4 and not _QUESTION.search(text)) or re.search(r"\b(?:it|that|they|them|those|these|this|he|she|(?:which|the|that|another) (?:one|other)s?)\b", text, re.I)
    topic = "tasks" if not app and re.search(r"\b(?:tasks?|to-?dos?|to do|deadlines?|due|urgent|overdue|reminders?)\b", text, re.I) else None
    if not app:
        topic = registry.topic(text) or topic
    return Understood("follow_up" if state.current_topic and short and not app else "new", text, app, topic)


def _claude(text: str, registry: Registry, app: str, again: str) -> Understood | None:
    def do(tool: str, **args: str) -> Understood:
        return Understood("new", text, "claude_code", route=Route(tool, {k: v for k, v in args.items() if v}))

    if _DISCONNECT.fullmatch(text):
        return do("disconnect_claude_code")
    if _CONNECT.fullmatch(text):
        return do("connect_claude_code")
    ready = registry.get("claude_code").status().state is Ready.AVAILABLE
    if m := _START_WORK.fullmatch(text):
        what = m["what"] or m["what2"]
        review = _WITH_REVIEW.search(what)
        if review:
            what = what[:review.start()] + what[review.end():]
        project = _IN_PROJECT.search(what)
        if project:
            what = what[:project.start()] + what[project.end():]
        return do("start_claude_work", objective=what.strip(" ,."), project=project["project"] if project else "", review="yes" if review else "")
    if m := _SEARCH_SESSIONS.fullmatch(text):
        if ready:
            return do("search_claude_sessions", query=(m["q"] or m["q2"]).strip(" ?.\"'"))
    elif ready and (again or _LIST_SESSIONS.search(text)) and (_ASKS_SERVICE.search(text) or _WHICH.search(text)):
        return do("list_claude_sessions", only="active" if _RUNNING.search(text) else "")
    if not ready and (_LIST_SESSIONS.search(text) or (app == "claude_code" and (again or _ASKS_SERVICE.search(text)))):
        state = registry.get("claude_code").status().state
        pending = ("connect_claude_code", {}) if state is Ready.NOT_CONFIGURED else None
        return Understood("new", text, "claude_code", route=Route(reply=registry.explain("claude_code", again), pending=pending))
    return None


def settle(state: ConversationState, u: Understood, original: str, calls: list[dict[str, Any]]) -> None:
    """Update the state from what was understood and what the tools really returned."""
    state.turn += 1
    route = u.route
    pending = route.pending if route and route.pending else None
    state.pending_action, state.pending_arguments = pending or (None, {})
    asked = u.kind == "clarification" and route and route.reply and route.reply.startswith("Do you mean")
    if asked:
        loose = names._LOOSE.search(u.text)
        state.question = {"app": u.app or "", "text": u.text, "heard": loose[0] if loose else ""}
        return
    state.question = None

    topic = u.app or u.topic
    for call in calls:
        result = call["result"]
        if not call["ok"]:
            continue
        state.last_tool_result = str(result)[:500]
        if isinstance(result, Result):
            if result.items:
                state.items, state.entity_turn = result.items, state.turn
                state.last_referenced_entity = result.entity or result.items[0]
            elif result.entity:
                state.last_referenced_entity, state.entity_turn = result.entity, state.turn
                if not result.entity["kind"].startswith("claude"):
                    state.items = []
            if state.last_referenced_entity and result.entity:
                topic = topic or TOPIC_OF_TOOL.get(result.entity["kind"])
    if state.entity and u.kind in ("follow_up", "correction") and not topic:
        topic = state.current_topic
    if not topic and u.kind in ("follow_up", "clarification", "correction"):
        topic = state.current_topic
    if topic != state.current_topic and not any(c["ok"] for c in calls) and u.kind == "new":
        state.last_referenced_entity, state.items = None, []  # the user has moved on
    state.current_topic = topic

    if u.kind in ("new", "correction", "clarification") and (u.app or route is None):
        state.last_request = u.text
    if u.app and (m := names.find(names.join_spelling(original), u.app)) and m.heard.lower() != names.BY_ID[u.app].label.lower():
        state.corrections[m.heard.lower()] = u.app
