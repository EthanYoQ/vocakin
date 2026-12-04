"""给界面截图用的演示数据：一个家长、一个孩子、两周的练习和会后报告（含一次补签、一张收藏的趣事卡）。

用法（在 server 目录）：
    uv run python tools/seed_demo.py --data-dir <空目录>
然后用同一个数据目录起服务端：VOCAKIN_DATA_DIR=<目录> VOCAKIN_SECRET_KEY=demo-secret-key-123456 \\
    VOCAKIN_ADMIN_USERNAME=demo_parent VOCAKIN_ADMIN_PASSWORD=demo-parent-pass uv run python -m vocakin
孩子账户 demo_kid / demo-kid-pass。key 是假的，只用来让首页能显示"可以聊天"，不会真的连模型。
"""

import argparse
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vocakin.config import CHILD_TIMEZONE  # noqa: E402
from vocakin.db import Database  # noqa: E402
from vocakin.models import (  # noqa: E402
    FunCard,
    NewReview,
    ReviewCheck,
    ReviewGoal,
    SessionMetrics,
    SessionReport,
    SkillEvidence,
    SkillGoal,
)
from vocakin.security import KeyCipher, hash_password  # noqa: E402

SECRET = "demo-secret-key-123456"

# (几天前, 孩子说了几句, 证据, 趣事卡)；4 天前没练，由补签卡补上
PLAN = [
    (13, 6, [("L2-03", "modelled")], None),
    (12, 6, [("L2-04", "modelled")], None),
    (8, 7, [("L2-03", "prompted"), ("L2-01", "independent")], None),
    (7, 6, [("L2-04", "prompted")], FunCard("The Cake That Ate Itself!", "Mia's birthday cake fell on the floor and the dog ate half of it.")),
    (6, 8, [("L2-03", "independent"), ("L2-05", "prompted")], None),
    (5, 6, [("L2-04", "independent")], FunCard("Right Teacher, Wrong Room!", "Mia's teacher walked into the wrong classroom and started teaching.")),
    (3, 7, [("L2-04", "independent"), ("L2-07", "prompted")], None),
    (2, 6, [("L2-02", "independent")], None),
    (1, 5, [("L2-03", "independent")], None),
    (0, 7, [("L2-05", "independent"), ("L2-07", "independent")],
     FunCard("Dragon Down, Dragon Up!", "Mia fell on the stage while practising the dragon dance, and everybody laughed.")),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, required=True)
    data_dir = ap.parse_args().data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(data_dir / "vocakin.db")
    cipher = KeyCipher(SECRET)
    parent = db.ensure_parent("demo_parent", hash_password("demo-parent-pass"))
    child = db.create_child(parent.id, nickname="Mia", grade="3", username="demo_kid",
                            password_hash=hash_password("demo-kid-pass"), level="L2", daily_minutes_limit=30,
                            turn_mode="natural", level_source="placement")
    db.update_child(child.id, persona_id="pip", persona_name="Pip", api_key_encrypted=cipher.encrypt("sk-demo-not-real"))
    today = datetime.now(CHILD_TIMEZONE).date()
    for days_ago, turns, evidence, card in PLAN:
        day = today - timedelta(days=days_ago)
        start = datetime.combine(day, time(19, 0), tzinfo=CHILD_TIMEZONE) if days_ago else \
            datetime.now(CHILD_TIMEZONE) - timedelta(minutes=12)
        s = db.start_session(child.id, start)
        db.set_session_goal(s.id, SkillGoal(evidence[0][0]))
        for i in range(turns):
            db.add_transcript_line(s.id, "companion", "What happened next?", start + timedelta(seconds=20 * i))
            db.add_transcript_line(s.id, "child", "We went to the park.", start + timedelta(seconds=20 * i + 8))
        db.end_session(s.id, start + timedelta(minutes=10), turns * 9_000)
        report = SessionReport(
            session_id=s.id, child_id=child.id, day=day, status="analyzed", goal=SkillGoal(evidence[0][0]),
            goal_outcome=evidence[0][1], evidence=tuple(SkillEvidence(k, v) for k, v in evidence),
            review_checks=(ReviewCheck("went into", "independent"),) if days_ago == 3 else (),
            new_reviews=(NewReview("went into", "went into", "L2-04"),) if days_ago == 5 else (),
            dropped_reviews=(), fun_card=card,
            highlight="In the end, everybody laughed and I laughed too!" if days_ago == 0 else None,
            hook="Did you practise the dragon dance again?" if days_ago == 0 else None, placement=None,
            metrics=SessionMetrics(speaking_ms=turns * 9_000, turns=turns, en_words=turns * 7, zh_words=turns * 0.8,
                                   questions=1 if days_ago % 2 else 0),
        )
        db.commit_analysis(report, (), start)
        if days_ago == 5:
            db.keep_fun_card(child.id, s.id, None, start)
    db.close()
    print(f"演示数据已写入 {data_dir}")


if __name__ == "__main__":
    main()
