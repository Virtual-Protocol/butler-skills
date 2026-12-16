"""options-account, retired. It kept each options venue's account on the Platforms tab.

The options-trading skill was split into one skill per venue (derive-xyz,
paradex-trade, rysk-finance), whose portfolio syncs now do this job. The
registry moves every options-account duty onto this version on its own
(forceUpdate: it never spends), and this version says so once, on its next check, and finishes.
It reads no account and calls no command.
"""

import bevo
import json
import os

PARAMS = json.loads(os.environ.get("PARAMS", "{}"))

WORDS = {
    "en": {
        "retired": {
            "text": "Your old options account watcher has stopped. Derive, Paradex and Rysk each have their own skill now, and those keep your Platforms rows. Ask me about your options any time."
        }
    },
    "ko": {
        "retired": {
            "text": "기존 옵션 계정 감시 작업이 종료되었습니다. 이제 Derive, Paradex, Rysk마다 전용 스킬이 있으며, 플랫폼 탭의 계정 정보는 각 스킬이 관리합니다. 옵션에 대해 궁금한 점은 언제든 물어보세요."
        }
    },
    "zh": {
        "retired": {
            "text": "旧的期权账户监控任务已停止。Derive、Paradex 和 Rysk 现在各有自己的技能，平台页面上的账户由它们维护。有任何期权问题，随时问我。"
        }
    }
}


def speaks():
    """The owner's app language, else English: this duty was filed before duties took one."""
    asked = str(PARAMS.get("LANGUAGE") or "").strip().lower()[:2]
    if asked in WORDS:
        return asked
    try:
        me = bevo.read("/me") or {}
        locale = str((me.get("user") or me).get("locale") or "").strip().lower()[:2]
    except Exception:  # noqa: BLE001 - not knowing the app's language is English, never a failed run
        locale = ""
    return locale if locale in WORDS else "en"


for tick in bevo.ticks():
    bevo.status("finished")
    bevo.done(WORDS[speaks()]["retired"]["text"])
