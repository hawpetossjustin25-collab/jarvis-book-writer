"""The yes/no gate in front of everything Jarvis can do.

Each tool has a permission level. Reading runs straight away; anything that changes a book, a setting, the
outside world or the app itself waits for the author's yes. The check lives here in code, not in Jarvis's
instructions, so Gemini cannot skip it: when a guarded tool is called the app stores the exact action, asks
the author, and runs that stored action only when the author's own words (typed or spoken) or a button say yes.
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Callable, Optional

log = logging.getLogger(__name__)

READ, SAFE, CHANGE, OUTSIDE, SYSTEM = "read", "safe", "change", "outside", "system"
LEVELS = (READ, SAFE, CHANGE, OUTSIDE, SYSTEM)
NEEDS_YES = (CHANGE, OUTSIDE, SYSTEM)
LEVEL_LABELS = {READ: "Read", SAFE: "Safe change", CHANGE: "Change", OUTSIDE: "Outside world", SYSTEM: "System"}

# Read-only, so no other module can relabel a tool at run time.
TOOL_LEVELS = MappingProxyType({
    "list_books": READ, "open_book": READ, "read_chapter": READ, "search_books": READ, "story_bible": READ,
    "writing_advice": READ, "job_status": READ, "war_briefing": READ, "find_gaps": READ, "list_proposals": READ,
    "list_posts": READ, "app_status": READ, "get_settings": READ, "recall_memories": READ,
    "remember": SAFE, "forget_memory": CHANGE,
    "add_note": SAFE, "play_audiobook": SAFE, "stop_audiobook": SAFE, "reading_speed": SAFE, "cancel_job": SAFE, "propose_idea": SAFE,
    "open_tab": SAFE, "app_action": SAFE,
    "create_book": CHANGE, "write_chapters": CHANGE, "set_book_length": CHANGE, "stop_writing": SAFE, "rewrite_chapter": CHANGE, "update_story_bible": CHANGE,
    "change_outline": CHANGE, "export_book": CHANGE, "decide_proposal": CHANGE,
    "change_setting": CHANGE, "undo_last_change": CHANGE,
    "publish_audiobook": OUTSIDE, "send_api": OUTSIDE,
    "list_upgrades": READ, "test_app": CHANGE, "test_tool_calling": SAFE,
    "terminal_watchdog_status": READ, "terminal_watchdog_scan": READ, "terminal_watchdog_hide": CHANGE,
    "brain_status": READ, "switch_brain": SAFE,
    "list_folder": READ, "read_file": READ, "computer_log": READ, "command_output": READ,
    "web_search": READ, "read_web_page": READ, "scrape_web_page": READ, "research_web": READ, "tax_lien_listings": READ, "online_tax_sales": READ, "best_tax_deals": READ, "explore_website": READ, "call_api": READ, "list_api_keys": READ, "hf_search": READ, "search_papers": READ, "hf_model_info": READ,
    "github_search": READ, "github_read": READ,
    "web_index_search": READ, "web_index_page": READ, "web_index_status": READ,
    "web_index_brief": READ, "web_index_facts": READ, "web_index_conflicts": READ,
    "web_index_improve": SAFE,
    # NEXUS Collective: looking is free; running work, limits and workers need a yes; letting a new computer in is System
    "collective_status": READ, "scheduler_status": READ, "scheduler_improve": CHANGE, "collective_task": READ, "collective_run": CHANGE, "collective_limits": CHANGE,
    "collective_worker": CHANGE, "collective_join_code": SYSTEM,
    "model_hub": READ, "model_plan": READ, "hardware_advice": READ, "model_route": READ, "model_install": OUTSIDE,
    "release_center": READ, "release_propose": CHANGE, "release_decide": SYSTEM,
    "phone_link": READ,
    # the author's Android phone: reading is free; texting, calling, tapping and the terminal wait for a yes
    "phone_setup": READ, "phone_status": READ, "phone_read_texts": READ, "phone_contacts": READ,
    "phone_notifications": READ, "phone_look": READ, "phone_open": SAFE,
    "phone_send_text": OUTSIDE, "phone_call": OUTSIDE, "phone_tap": CHANGE, "phone_type": CHANGE,
    "phone_press": CHANGE, "phone_pair_debugging": CHANGE, "phone_terminal": SYSTEM,
    "web_index_explore": SAFE, "web_index_refresh": SAFE, "web_index_continue": SAFE,
    "write_file": SYSTEM, "edit_file": SYSTEM, "make_folder": SYSTEM, "move_path": SYSTEM,
    "delete_path": SYSTEM, "run_command": SYSTEM, "download_file": SYSTEM, "github_download": SYSTEM,
    "voice_cast": READ, "cast_voices": CHANGE, "set_voice": CHANGE, "swap_voices": CHANGE, "hear_voice": SAFE,
    "show_planner": READ, "list_reminders": READ,
    "add_to_planner": SAFE, "update_planner_item": SAFE, "set_reminder": SAFE, "change_reminder": SAFE,
    "cancel_reminder": SAFE, "snooze_reminder": SAFE, "stop_alarm": SAFE,
    "delete_planner_item": CHANGE, "plan_writing_schedule": CHANGE,
    "build_upgrade": SYSTEM, "install_upgrade": SYSTEM, "undo_upgrade": SYSTEM,
    "list_programs": READ, "system_info": READ, "read_clipboard": READ, "look_at_screen": READ,
    "open_item": SAFE, "copy_to_clipboard": SAFE, "media_control": SAFE,
    "research_status": READ, "research_notes": READ, "research_topic": SAFE, "change_research": SAFE,
    "research_now": SAFE, "researcher_switch": SAFE,
    "tutor_courses": READ, "tutor_sources": READ, "tutor_start": SAFE, "tutor_lesson": SAFE, "tutor_answer": SAFE,
    "tutor_ask": SAFE, "tutor_research": SAFE, "tutor_delete": CHANGE,
    "tutor_reteach": CHANGE,
    # 2 a Million only has practice money: nothing it does reaches the outside world
    "million_status": READ, "million_plans": READ, "million_catalog": READ, "million_ways": READ,
    "million_ledger": READ, "million_leaderboard": READ, "million_how": READ, "million_imports": READ, "million_learn": SAFE, "million_idea": SAFE, "million_round": SAFE,
    "million_limits": SAFE,
    "openclaw_status": READ, "openclaw_task": SYSTEM, "openclaw_make_game": SYSTEM,
    "openclaw_take_over_game": SYSTEM,
    # the asset repository only keeps copies (never overwrites); putting something in a game (now or by a request the
    # factory fills later) changes the game; the
    # slots run Zubzero on a game by themselves, so starting them is System
    "asset_repo_search": READ, "asset_repo_info": READ, "asset_repo_status": READ, "asset_repo_add": CHANGE,
    "asset_repo_version": CHANGE, "asset_repo_use": CHANGE, "asset_repo_request": CHANGE,
    "menu_create": CHANGE, "menu_revise": CHANGE, "menu_show": READ, "menu_finished": READ, "menu_install": CHANGE,
    "menu_check": OUTSIDE, "menu_concept": CHANGE,
    # the component engine: checks and combinations run found code in Godot, so they are Outside world like menu_check
    "component_scan": CHANGE, "component_search": READ, "component_show": READ, "component_compatible": READ,
    "component_plan": READ, "component_check": OUTSIDE, "component_combine": OUTSIDE, "component_variation": OUTSIDE,
    "component_use": CHANGE, "component_license": CHANGE, "component_jobs": READ,
    "game_slots_status": READ, "game_slot_assign": SYSTEM, "game_slot_control": CHANGE, "game_slot_task": SAFE,
    "game_slot_promote": CHANGE,
    # film slots (AceBot Films) work the same way; rendering runs the film project's code in Godot
    "film_slot_new": SYSTEM, "film_slots_status": READ, "film_slot_control": CHANGE, "film_slot_task": SAFE,
    "film_render": OUTSIDE,
    "steam_status": READ, "steam_setup": CHANGE, "steam_install": SYSTEM, "steam_signin": SYSTEM,
    "steam_upload": OUTSIDE, "openclaw_setup": SYSTEM,
    "brain_lab_status": READ, "brain_lab_switch": SAFE, "brain_lab_round": SAFE, "drop_research": CHANGE,
    # the Atlanta game only changes the game, so moves need no yes; starting over does
    "game_status": READ, "game_market": READ, "game_inspect": READ, "game_renovation_quotes": READ,
    "game_tax_sale": READ, "game_tax_deeds": READ, "game_lesson": READ,
    "game_offer": SAFE, "game_renovate": SAFE, "game_list_property": SAFE, "game_rent_out": SAFE,
    "game_go_to_tax_sale": SAFE, "game_start_auction": SAFE, "game_bid": SAFE, "game_pass": SAFE,
    "game_foreclose": SAFE, "game_start_company": SAFE, "game_staff": SAFE, "game_close_company": SAFE,
    "game_calls": SAFE, "game_answer_call": SAFE, "game_advance": SAFE, "game_dev": SAFE,
    "game_new": CHANGE, "game_goal": READ, "game_transit": READ, "game_car_lot": READ,
    "game_take_loan": SAFE, "game_title": READ, "game_timeline": READ, "game_go_forward": SAFE, "game_go_back": SAFE, "game_clear_title": SAFE,
    "game_add_cash": SAFE, "game_cash_adds": READ, "game_take_personal_loan": SAFE, "game_fund_bidder": SAFE, "game_repay_loan": SAFE, "game_buy_transit": SAFE, "game_upgrade_transit": SAFE,
    "game_stock_cars": SAFE, "game_trading": READ, "game_open_trading": SAFE, "game_trading_funds": SAFE,
    "game_trading_agents": SAFE, "game_bidder": READ, "game_hire_bidder": SAFE, "game_fire_bidder": SAFE,
    "game_learn": SAFE, "game_back_to_game": SAFE,
    # Imagination only changes its own save, so moves need no yes; starting over does
    "imagination_status": READ, "imagination_look": READ, "imagination_wand": READ, "imagination_rivals": READ,
    "imagination_missions": READ, "imagination_map": READ, "imagination_clocks": READ, "imagination_lore": READ,
    "imagination_story": SAFE, "imagination_go": SAFE, "imagination_take": SAFE, "imagination_use": SAFE,
    "imagination_combo": SAFE, "imagination_step_through": SAFE, "imagination_wait": SAFE,
    "imagination_companions": SAFE, "imagination_fight": SAFE, "imagination_search": SAFE,
    "imagination_forge": SAFE, "imagination_teach_book": SAFE, "imagination_new": CHANGE,
    # Agent S: switching and checking are free; a task runs the computer (screen, keys, terminal), so it needs a yes
    "switch_assistant": SAFE, "agent_s_status": READ, "agent_s_stop": SAFE, "agent_s_task": SYSTEM,
    # Game Studio apps: looking and testing are free, changing the game or its art needs a yes, running any code
    # inside Godot or Blender is a System action
    # InsanePrime: looking, lessons and proposing a change (nothing saved) are free; making or saving files needs a
    # yes; opening an app or running the game starts a program on the computer
    "insaneprime_list": READ, "insaneprime_status": READ, "insaneprime_output": READ, "insaneprime_read": READ, "insaneprime_lesson": READ,
    "insaneprime_propose_change": SAFE, "insaneprime_reject_change": SAFE, "insaneprime_check": OUTSIDE, "insaneprime_open": SAFE,
    "insaneprime_new": CHANGE, "insaneprime_apply_change": CHANGE, "insaneprime_add_task": CHANGE, "insaneprime_plan": READ,
    "insaneprime_save_plan": CHANGE, "insaneprime_finish_task": CHANGE, "insaneprime_open_godot": OUTSIDE,
    "insaneprime_run": OUTSIDE, "insaneprime_open_art": OUTSIDE,
    "insaneprime_tell": SAFE, "insaneprime_queue": READ, "insaneprime_work": SAFE, "insaneprime_checkpoint": SAFE,
    "insaneprime_work_plan": SAFE, "insaneprime_work_review": SAFE, "insaneprime_check_updates": READ,
    # Jarvis's own work queue and plan gate (books, upgrades, research, computer jobs)
    "jarvis_tell": SAFE, "jarvis_queue": READ, "jarvis_work": SAFE, "jarvis_checkpoint": SAFE,
    "jarvis_work_plan": SAFE, "jarvis_work_review": SAFE,
    "studio_status": READ, "studio_guide": READ, "studio_open": SAFE, "godot_check_script": READ,
    "godot_get_setting": READ, "godot_list": READ, "godot_run_tests": SAFE, "blender_scene_info": READ,
    "finished_books": READ, "godot_write_script": CHANGE, "godot_new_scene": CHANGE, "godot_set_setting": CHANGE,
    "godot_import": CHANGE, "godot_export": CHANGE, "blender_add_object": CHANGE, "blender_export": CHANGE,
    "krita_export": CHANGE, "material_maker_export": CHANGE, "send_art_to_game": CHANGE, "book_to_game": CHANGE,
    "book_rights": CHANGE, "godot_run_code": SYSTEM, "blender_run_code": SYSTEM,
    "horde3d_check": SAFE, "horde3d_install": SYSTEM,
    "assets_status": READ, "image_make": CHANGE, "model_from_image": CHANGE, "asset_make": CHANGE,
    "terrain_make": CHANGE, "assets_install": SYSTEM,
    "game_report": READ, "game_data_query": READ, "game_data_refresh": SAFE, "game_playtest": SAFE,
    "game_events_install": CHANGE,
    "scout_github": READ, "scout_finds": READ, "find_parts": READ, "read_part": READ, "scout_watch": SAFE,
    "sports_games": READ, "sports_bankroll": READ, "sports_tickets": READ, "sports_explain_odds": READ,
    "kalshi_candidates": READ, "kalshi_learner_status": READ, "kalshi_scan": SAFE,
    "sports_game_start": SAFE, "sports_bet": SAFE, "sports_settle": SAFE, "sports_advance": SAFE,
    "sports_lesson": SAFE, "kalshi_settings": SAFE,
    "matter_status": READ, "matter_briefing": READ, "matter_regions": READ, "matter_businesses": READ,
    "matter_inventions": READ, "matter_leaderboard": READ, "matter_research": READ, "matter_knowledge": READ,
    "matter_people": READ, "matter_person": READ, "matter_collective": READ,
    "matter_acceleration": READ, "matter_start": SAFE, "matter_submit": SAFE, "matter_improve": SAFE,
    "matter_build_lines": SAFE, "matter_company": SAFE, "matter_investigate": SAFE, "matter_simulate": SAFE,
    "matter_new_game": CHANGE, "matter_record_evidence": CHANGE, "matter_lookup": READ, "matter_backups": READ,
    "matter_backup": SAFE, "matter_restore_backup": CHANGE, "matter_design_building": SAFE,
    "matter_design_bridge": SAFE, "matter_structures": READ, "matter_check_structure": READ,
    "matter_export_structure": SAFE,
    "game_tests_report": READ, "game_tests_failures": READ, "game_tests_review": READ, "game_tests_run": SAFE, "game_tests_run_apps": SYSTEM,
    "game_tests_rsi": READ, "game_tests_library": READ, "game_tests_drill": SAFE,
    "rsi_suggestions": READ, "rsi_suggest": OUTSIDE, "rsi_sign_in": OUTSIDE,
    "scout_skip": SAFE, "take_part": CHANGE, "forget_part": CHANGE, "use_part": SYSTEM,
    "close_program": CHANGE, "type_text": CHANGE, "press_keys": CHANGE, "click_screen": CHANGE,
})
# Replacing the app's own code always waits for a yes, even in Full control.
ALWAYS_ASK = ("install_upgrade", "undo_upgrade", "release_decide")
FULL_CONTROL_SETTING = "full_control"
OPENCLAW = "openclaw"  # the source of a call that came from OpenClaw through the Jarvis bridge

ASKING_NOTE = ("Not done yet: the app is asking the author yes or no. In one short sentence tell them what you "
               "want to do and ask yes or no. Do not call this tool again; the app hears their answer itself "
               "and tells you what happened.")

_YES = re.compile(r"\b(yes|yeah|yep|yup|yea|sure|ok|okay|koay|approved?|confirm(ed)?|go ahead|do it|"
                  r"sounds good|that'?s fine|please do|absolutely|of course)\b", re.I)
_NO = re.compile(r"\b(no|nope|nah|don'?t|do not|cancel|deny|denied|never ?mind|stop|wait|hold on|not yet)\b", re.I)


def heard_answer(text: str) -> Optional[bool]:
    """True for a clear yes, False for a clear no, None when it is unclear (or both)."""
    yes, no = bool(_YES.search(text or "")), bool(_NO.search(text or ""))
    return None if yes == no else yes


def level_of(tool: str) -> str:
    """The built-in level, else the one a self-upgrade gave its new tool; anything unlisted (or with an unknown
    level) is treated as the most sensitive."""
    if tool in TOOL_LEVELS:
        return TOOL_LEVELS[tool]
    from jarvis_books.assistant.upgrade_levels import ADDED_TOOL_LEVELS
    level = ADDED_TOOL_LEVELS.get(tool, SYSTEM)
    return level if level in LEVELS else SYSTEM


@dataclass
class Request:
    id: int
    tool: str
    args: dict
    level: str
    summary: str
    source: str
    created_at: float
    execute: Callable[[], dict] = field(repr=False)
    armed: bool = True
    heard: str = ""


class PermissionGate:
    """One open question at a time; an answer applies only to the request it was given for."""

    def __init__(self, library=None, ttl_s: float = 120.0, clock: Callable[[], float] = time.time):
        self.library = library
        self.ttl_s = ttl_s
        self.clock = clock
        self.pending: Optional[Request] = None
        self.allowed: set[str] = set()  # Change-level tools allowed for the rest of this app session
        self.full_control: Callable[[], bool] = lambda: False  # set by the Studio from Settings
        self.openclaw_control: Callable[[], bool] = lambda: False  # OpenClaw's own full-control switch
        self._lock = threading.RLock()
        self._listeners: list[Callable[[str, dict], None]] = []
        self._next_id = 1

    # ---- listeners --------------------------------------------------------------------
    def subscribe(self, listener: Callable[[str, dict], None]) -> None:
        self._listeners.append(listener)

    def _notify(self, event: str, info: dict) -> None:
        for fn in list(self._listeners):
            try:
                fn(event, info)
            except Exception:
                log.exception("permission listener failed")

    # ---- asking -----------------------------------------------------------------------
    def decide(self, tool: str, source: str = "ai") -> str:
        """'free' (no question), 'auto' (allowed for this session) or 'ask'. A call from OpenClaw is also
        allowed while OpenClaw has full control; installing or undoing an upgrade always asks."""
        level = level_of(tool)
        if level not in NEEDS_YES:
            return "free"
        if tool not in ALWAYS_ASK and (self._full_control() or (source == OPENCLAW and self._openclaw_control())):
            return "auto"
        return "auto" if level == CHANGE and tool in self.allowed else "ask"

    def _full_control(self) -> bool:
        return self._switch(self.full_control, "full control")

    def _openclaw_control(self) -> bool:
        return self._switch(self.openclaw_control, "OpenClaw full control")

    @staticmethod
    def _switch(read: Callable[[], bool], what: str) -> bool:
        try:
            return bool(read())
        except Exception:
            log.exception("%s check failed", what)
            return False

    def record_auto(self, tool: str, args: dict, summary: str, source: str) -> None:
        self._log_new(tool, level_of(tool), summary, args, source, "auto")

    def request(self, tool: str, args: dict, summary: str, execute: Callable[[], dict], source: str = "ai") -> Request:
        with self._lock:
            old = self.pending
            if old is not None:
                self._settle_log(old, "replaced", "", None)
            args = copy.deepcopy(args)
            level = level_of(tool)
            rid = self._log_new(tool, level, summary, args, source, "pending")
            # A spoken yes only counts once Jarvis has finished asking (after his turn ends).
            req = Request(rid, tool, args, level, summary, source, self.clock(), execute, armed=source != "voice")
            self.pending = req
        if old is not None:
            self._notify("closed", {"request": old, "status": "replaced"})
        self._notify("asking", {"request": req})
        return req

    def arm(self) -> None:
        with self._lock:
            if self.pending is not None and not self.pending.armed:
                self.pending.armed, self.pending.heard = True, ""

    # ---- answering --------------------------------------------------------------------
    def answer(self, yes: bool, request_id: Optional[int] = None, allow_session: bool = False,
               via: str = "button") -> Optional[dict]:
        """Settle the open request. Returns None when there is nothing (or a different request) to answer."""
        with self._lock:
            req = self.pending
            if req is None or (request_id is not None and request_id != req.id):
                return None
            self.pending = None
            if self.clock() - req.created_at > self.ttl_s:
                self._settle_log(req, "expired", via, None)
                outcome = {"request": req, "status": "expired", "approved": False, "result": None}
                self._notify("closed", outcome)
                return outcome
            if yes and allow_session and req.level == CHANGE:
                self.allowed.add(req.tool)
        result = None
        if yes:
            try:
                result = req.execute()
            except Exception as exc:  # the tool's own errors are already turned into dicts; this is a safety net
                log.exception("approved action %s failed", req.tool)
                result = {"error": f"{type(exc).__name__}: {exc}"}
        status = "approved" if yes else "denied"
        self._settle_log(req, status, via, result)
        outcome = {"request": req, "status": status, "approved": yes, "result": result}
        self._notify("closed", outcome)
        return outcome

    def hear(self, text: str) -> Optional[dict]:
        """The author's own words (typed, or the transcript of their voice). A clear yes/no settles the request."""
        with self._lock:
            req = self.pending
            if req is None or not req.armed or not (text or "").strip():
                return None
            req.heard += text if req.source == "voice" else " " + text
            decision = heard_answer(req.heard)
            if decision is None:
                return None
            rid = req.id
        return self.answer(decision, rid, via="voice" if req.source == "voice" else "text")

    def expire_stale(self) -> None:
        with self._lock:
            req = self.pending
            if req is None or self.clock() - req.created_at <= self.ttl_s:
                return
            self.pending = None
            self._settle_log(req, "expired", "", None)
        self._notify("closed", {"request": req, "status": "expired", "approved": False, "result": None})

    def forget_allowances(self) -> None:
        self.allowed.clear()

    # ---- log --------------------------------------------------------------------------
    def _log_new(self, tool, level, summary, args, source, status) -> int:
        if self.library is not None:
            return self.library.log_permission(tool, level, summary, args, source, status)
        with self._lock:
            rid, self._next_id = self._next_id, self._next_id + 1
            return rid

    def _settle_log(self, req: Request, status: str, via: str, result: Optional[dict]) -> None:
        if self.library is not None:
            self.library.settle_permission(req.id, status, via, json.dumps(result, ensure_ascii=False)[:2000]
                                           if result is not None else "")


def outcome_note(outcome: dict) -> str:
    """What to tell Gemini after the author answered."""
    req: Request = outcome["request"]
    if outcome["status"] == "expired":
        return f"(App note: the question '{req.summary}' timed out with no answer, so nothing was done.)"
    if not outcome["approved"]:
        return f"(App note: the author said NO to '{req.summary}'. It was not done.)"
    result = json.dumps(outcome["result"], ensure_ascii=False)[:1500]
    return f"(App note: the author said YES to '{req.summary}'. It has been done. Result: {result})"
