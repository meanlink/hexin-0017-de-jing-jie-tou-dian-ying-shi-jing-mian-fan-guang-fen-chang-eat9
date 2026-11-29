from psycopg.types.json import Jsonb

from core.db import transaction
from core.errors import DomainError
from core.jobs import enqueue
from domain.agglomeration import summarize
from domain.continuity_features import vectors
from domain.day_locks import meter_day
from domain.reflections import day_takes
from domain.ward_engine import Ward, cut, start_frontier

MIN_TAKES = 4
MAX_TAKES = 4000
MIN_SHOTS = 2
CHECKPOINT = 128
FEATURE_KEY = "ward-v1"
# 提前定组要比阈值留出浮点余量，宁可多算一步，也不把临界合并算漏。
MARGIN = 1e-12


def sample_takes(conn, day, cutoff):
    """提交时圈定的样本：当日编号不超过 cutoff 的测次，迟到记录不进本批。"""
    return conn.execute(
        """SELECT t.*, s.camera_axis FROM reflection_takes t
           JOIN exterior_shots s ON t.shot=s.code
           WHERE s.shoot_day=%s AND t.id<=%s
           ORDER BY t.id LIMIT %s""",
        (day, cutoff, MAX_TAKES + 1),
    ).fetchall()


def validate(takes):
    if len(takes) < MIN_TAKES or len({row["shot"] for row in takes}) < MIN_SHOTS:
        raise DomainError(409, "Compare at least four takes across two shots before grouping")
    if len(takes) > MAX_TAKES:
        raise DomainError(409, f"More than {MAX_TAKES} takes, split the survey across shooting days")


def ensure_run(conn, day, cutoff, takes):
    """同一批样本共用一棵合并树：日期 + 圈样边界 + 特征版本唯一。"""
    row = conn.execute(
        """INSERT INTO ward_runs(shoot_day,cutoff,take_count,feature_key)
           VALUES (%s,%s,%s,%s)
           ON CONFLICT (shoot_day,cutoff,feature_key) DO NOTHING
           RETURNING id""",
        (day, cutoff, len(takes), FEATURE_KEY),
    ).fetchone()
    if row is not None:
        return conn.execute(
            "UPDATE ward_runs SET frontier=%s, updated_at=now() WHERE id=%s RETURNING *",
            (start_frontier(vectors(takes)), row["id"]),
        ).fetchone()
    run = conn.execute(
        "SELECT * FROM ward_runs WHERE shoot_day=%s AND cutoff=%s AND feature_key=%s",
        (day, cutoff, FEATURE_KEY),
    ).fetchone()
    if run is None:
        raise DomainError(409, "The shared merge tree could not be locked")
    if int(run["take_count"]) != len(takes):
        raise DomainError(409, "The shared merge tree does not match this sample")
    return run


def load_run(conn, run_id, *, lock=False):
    clause = " FOR UPDATE" if lock else ""
    run = conn.execute(f"SELECT * FROM ward_runs WHERE id=%s{clause}", (run_id,)).fetchone()
    if run is None:
        raise DomainError(409, "The shared merge tree is missing")
    rows = conn.execute(
        "SELECT left_node, right_node, distance FROM ward_merges WHERE run_id=%s ORDER BY step",
        (run_id,),
    ).fetchall()
    chain = conn.execute(
        "SELECT node FROM ward_chain WHERE run_id=%s ORDER BY position", (run_id,)
    ).fetchall()
    merges = [(row["left_node"], row["right_node"], row["distance"]) for row in rows]
    return run, merges, [row["node"] for row in chain]


def decidable(run, threshold):
    """余下合并的最小距离都在阈值之上，当下切分即终局。"""
    if run["status"] == "complete":
        return True
    frontier = run["frontier"]
    limit = float(threshold) + max(MARGIN, abs(float(threshold)) * MARGIN)
    return frontier is not None and float(frontier) >= limit


def get(conn, survey_id):
    survey = conn.execute(
        "SELECT * FROM reflection_surveys WHERE id=%s", (survey_id,)
    ).fetchone()
    if survey is None:
        raise DomainError(404, "Continuity survey does not exist")
    return survey


def describe(conn, survey_id):
    survey = get(conn, survey_id)
    run = None
    if survey["run_id"] is not None:
        run = conn.execute("SELECT * FROM ward_runs WHERE id=%s", (survey["run_id"],)).fetchone()
    return {
        "id": survey["id"],
        "shoot_day": survey["shoot_day"],
        "cutoff": survey["cutoff"],
        "distance": survey["distance"],
        "status": survey["status"],
        "job_id": survey["job_id"],
        "report": survey["report"],
        "run": None if run is None else {
            "id": run["id"],
            "take_count": run["take_count"],
            "merges_done": run["merges_done"],
            "frontier": run["frontier"],
            "status": run["status"],
        },
        "finished_at": survey["finished_at"],
    }


def finalize(conn, survey_id):
    """按已存的合并进度切分，登记本批成员；重复调用幂等。"""
    survey = conn.execute(
        "SELECT * FROM reflection_surveys WHERE id=%s FOR UPDATE", (survey_id,)
    ).fetchone()
    if survey is None:
        raise DomainError(404, "Continuity survey does not exist")
    if survey["status"] == "complete":
        return survey["report"]
    if survey["status"] == "failed":
        raise DomainError(409, "This continuity survey failed; request it again")
    run, merges, _chain = load_run(conn, survey["run_id"])
    if not decidable(run, survey["distance"]):
        raise DomainError(409, "The merge tree has not reached this threshold yet")
    takes = sample_takes(conn, survey["shoot_day"], survey["cutoff"])
    if len(takes) != int(run["take_count"]):
        raise DomainError(409, "The survey sample no longer matches the merge tree")
    groups = cut(merges, len(takes), float(survey["distance"]))
    clusters = summarize([[takes[leaf] for leaf in group] for group in groups])
    report = {"method": "Ward agglomerative", "take_count": len(takes), "clusters": clusters}
    conn.execute("DELETE FROM survey_members WHERE survey_id=%s", (survey_id,))
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO survey_members VALUES (%s,%s,%s)",
            [(survey_id, takes[leaf]["id"], number)
             for number, group in enumerate(groups, 1) for leaf in group],
        )
    conn.execute(
        """UPDATE reflection_surveys SET report=%s, status='complete', finished_at=now()
           WHERE id=%s""",
        (Jsonb(report), survey_id),
    )
    return report


def submit(conn, day, threshold):
    """圈样并提交一批：能定组的直接给结果，其余登记待算并派工。"""
    meter_day(conn, day)
    latest = day_takes(conn, day, limit=1)
    cutoff = latest[0]["id"] if latest else None
    if cutoff is None:
        raise DomainError(409, "No reflection takes are registered for this shoot day")
    takes = sample_takes(conn, day, cutoff)
    validate(takes)
    run = ensure_run(conn, day, cutoff, takes)
    survey = conn.execute(
        """INSERT INTO reflection_surveys(shoot_day,cutoff,distance,report,status,run_id)
           VALUES (%s,%s,%s,NULL,'pending',%s) RETURNING id""",
        (day, cutoff, threshold, run["id"]),
    ).fetchone()
    survey_id = survey["id"]
    job = enqueue(conn, "reflection_survey", {"survey_id": survey_id})
    conn.execute("UPDATE reflection_surveys SET job_id=%s WHERE id=%s", (job["id"], survey_id))
    if decidable(run, threshold):
        report = finalize(conn, survey_id)
        conn.execute(
            """UPDATE jobs SET status='succeeded', result=%s, completed_at=now(),
                   heartbeat_at=now() WHERE id=%s""",
            (Jsonb({"survey_id": survey_id, "status": "complete", **report}), job["id"]),
        )
        return {
            "id": job["id"],
            "kind": job["kind"],
            "status": "succeeded",
            "job_id": job["id"],
            "survey_id": survey_id,
            "survey_status": "complete",
            "take_count": len(takes),
            **report,
        }
    return {
        "id": job["id"],
        "kind": job["kind"],
        "status": job["status"],
        "job_id": job["id"],
        "survey_id": survey_id,
        "survey_status": "pending",
        "take_count": len(takes),
        "message": "Groups are not settled at this threshold yet; the shared merge tree is running",
    }


def _commit_progress(conn, run, merges, engine, job_id):
    """把检查点写入合并树；若另一进程已推进则返回 False。"""
    fresh = engine.merges[len(merges):]
    complete = engine.complete
    frontier = None if complete else engine.frontier()
    written = conn.execute(
        """UPDATE ward_runs SET merges_done=%s, frontier=%s, status=%s, updated_at=now()
           WHERE id=%s AND merges_done=%s RETURNING id""",
        (len(engine.merges), frontier, "complete" if complete else "running",
         run["id"], len(merges)),
    ).fetchone()
    if written is None:
        return False
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO ward_merges(run_id,step,left_node,right_node,distance) "
            "VALUES (%s,%s,%s,%s,%s)",
            [(run["id"], len(merges) + offset, left, right, distance)
             for offset, (left, right, distance) in enumerate(fresh)],
        )
    conn.execute("DELETE FROM ward_chain WHERE run_id=%s", (run["id"],))
    if engine.chain:
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO ward_chain(run_id,position,node) VALUES (%s,%s,%s)",
                [(run["id"], position, node) for position, node in enumerate(engine.chain)],
            )
    if job_id is not None:
        conn.execute("UPDATE jobs SET heartbeat_at=now() WHERE id=%s", (job_id,))
    return True


def advance_once(survey_id, job_id=None, engine=None):
    """读入已存的合并进度，续算一个检查点并一次提交。

    engine 可传入调用方上一轮留下的内存树，省去逐检查点重建距离矩阵；
    与数据库进度不符时会自动放弃并从库里重建。
    """
    with transaction() as conn:
        survey = get(conn, survey_id)
        if survey["status"] != "pending":
            return False, None
        run, merges, chain = load_run(conn, survey["run_id"], lock=True)
        if decidable(run, survey["distance"]):
            return False, None
        takes = sample_takes(conn, survey["shoot_day"], survey["cutoff"])
        validate(takes)
        if len(takes) != int(run["take_count"]):
            raise DomainError(409, "The survey sample no longer matches the merge tree")
        if engine is None or len(engine.merges) != len(merges) or engine.count != len(takes):
            engine = Ward(vectors(takes), merges, chain)
        target = len(engine.merges) + CHECKPOINT
        while not engine.complete and len(engine.merges) < target:
            engine.step()
        if not _commit_progress(conn, run, merges, engine, job_id):
            return True, None
        return True, engine


def execute(survey_id, job_id=None):
    """worker 任务：推进共用合并树，直到本阈值可以定组；可从中断处续算。"""
    engine = None
    while True:
        with transaction() as conn:
            survey = get(conn, survey_id)
            if survey["status"] == "complete":
                return {"survey_id": survey_id, "status": "complete", **(survey["report"] or {})}
            if survey["status"] == "failed":
                raise DomainError(409, "This continuity survey failed; request it again")
            run, _merges, _chain = load_run(conn, survey["run_id"])
            if decidable(run, survey["distance"]):
                report = finalize(conn, survey_id)
                return {"survey_id": survey_id, "status": "complete", **report}
        _progressed, engine = advance_once(survey_id, job_id, engine)


def mark_failed(survey_id):
    with transaction() as conn:
        conn.execute(
            """UPDATE reflection_surveys SET status='failed', finished_at=now()
               WHERE id=%s AND status='pending'""",
            (survey_id,),
        )
