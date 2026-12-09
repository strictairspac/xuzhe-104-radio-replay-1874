from app import deltas, feedback, inventory, journal, observability, policies, release_checks, releases
from app.access import Actor
from app.db import Store
from app.domain.contracts import COMMANDS, DEMOS, OTHER_POLICY, POLICY, PROFILE, RECORDS
from app.errors import BusinessError, Conflict
from app.jsoncodec import integer, object_value
import logging
import platform
from app.mutations import operate
from app.search import live_search

LOG = logging.getLogger("catalog.checks")


class CatalogService:
    def __init__(self, database):
        self.store = Store(database)
        self.store.initialize()

    def seed(self):
        with self.store.transaction(write=True) as db:
            current = releases.active(db)
            if current is not None:
                return {"created": False, **current}
            inventory.ingest(db, [{"id": row["id"], "sequence": 1, "record": row} for row in RECORDS])
            revision = policies.stage(db, POLICY, "seed")["revision"]
            alternate = policies.stage(db, OTHER_POLICY, "seed")["revision"]
            release = releases.publish(db, revision, 0, "seed", "seed")
            journal.append(db, "seed", "seed", release["generation"], {"alternate_revision": alternate})
            return {"created": True, **release}

    def profile(self):
        return {**PROFILE, "operations": COMMANDS, "sample_queries": [item[0] for item in DEMOS]}

    def status(self):
        mode = self.store.check()
        with self.store.transaction() as db:
            release = releases.active(db)
        return {"status": "ok", "python": platform.python_version(), "journal_mode": mode, "generation": release["generation"] if release else 0}

    def info(self, actor):
        actor.require("preview")
        with self.store.transaction() as db:
            return {"current": releases.active(db), "policies": policies.inventory(db),
                    "releases": releases.all_releases(db), "input_high_water": inventory.change_number(db)}

    def search(self, actor, query, observe=False):
        actor.require("search")
        if type(observe) is not bool:
            raise BusinessError("observe must be boolean")
        with self.store.transaction(write=observe) as db:
            result = live_search(db, query, actor)
            if observe:
                result["impression_id"] = feedback.expose(db, actor.name, result["generation"], result)
            return result

    def preview(self, actor, payload):
        actor.require("preview")
        with self.store.transaction() as db:
            report = release_checks.preview(db, actor, payload)
        # Persist the duty result in its own short write transaction so the
        # read-only evaluation never upgrades to a write lock while a release
        # is in flight.  The report itself is always returned to the caller.
        try:
            with self.store.transaction(write=True) as run_db:
                release_checks.record_run(run_db, actor.name, "preview", report)
        except Exception:
            LOG.exception("Failed to persist preview check result")
        return report

    # The duty desk calls the same evaluation a "check"; keep that name as an
    # alias for the preview entry point.
    def check(self, actor, payload):
        return self.preview(actor, payload)

    def check_runs(self, actor, after=0, limit=50):
        actor.require("preview")
        with self.store.transaction() as db:
            return release_checks.list_runs(db, after, limit)

    def deltas(self, actor, after=0, ceiling=None, limit=25):
        actor.require("preview")
        with self.store.transaction() as db:
            return deltas.changes_page(db, after, ceiling, limit)

    def events(self, actor, after=0):
        actor.require("audit")
        with self.store.transaction() as db:
            return journal.recent(db, after)

    def measurements(self, actor, generation):
        actor.require("audit")
        with self.store.transaction() as db:
            return observability.measurements(db, generation)

    def add_feedback(self, actor, payload):
        actor.require("feedback")
        with self.store.transaction(write=True) as db:
            return feedback.record(db, actor.name, payload)

    def edit(self, actor, action, body, key):
        actor.require("publish" if action in {"publish", "rollback"} else
                      "workflow" if action == "operate" else "edit")
        body = object_value(body)
        try:
            with self.store.transaction(write=True) as db:
                def apply():
                    if action == "ingest":
                        output = inventory.ingest(db, body.get("events"))
                    elif action == "stage":
                        output = policies.stage(db, body.get("policy"), actor.name)
                    elif action == "publish":
                        output = release_checks.publish(db, actor, body)
                    elif action == "rollback":
                        current = releases.require_generation(db, body.get("expected_generation"))
                        if current is None:
                            raise BusinessError("No publication to roll back")
                        output = releases.publish(db, current["revision"], current["generation"], actor.name,
                                                  "rollback", integer(body.get("target_generation"), "target_generation", 1))
                    elif action == "operate":
                        output = operate(db, actor, body.get("command"), body.get("payload", {}),
                                         body.get("expected_generation"))
                    else:
                        raise BusinessError("Unknown change operation")
                    current = releases.active(db)
                    journal.append(db, actor.name, action, current["generation"] if current else None,
                                   {"result": {name: item for name, item in output.items() if name != "response"}})
                    return output
                return journal.once(db, actor.name, key, action, body, apply)
        except Conflict as error:
            # A rejected release rolls its whole transaction back, including
            # any in-tx check-run row.  Persist the duty report independently
            # so the failed check result is retained alongside the old release.
            report = error.details.get("report") if isinstance(error.details, dict) else None
            if action == "publish" and isinstance(report, dict):
                try:
                    with self.store.transaction(write=True) as run_db:
                        release_checks.record_run(run_db, actor.name, "publish", report)
                except Exception:  # retention must never mask the release conflict
                    LOG.exception("Failed to persist rejected release check result")
            raise

    def demo(self):
        self.seed()
        actor = Actor("demo-viewer", "viewer")
        examples = []
        for query, expected in DEMOS:
            result = self.search(actor, query)
            actual = result["items"][0]["id"] if result["items"] else None
            examples.append({"query": query, "expected": expected, "actual": actual,
                             "pass": actual == expected, "generation": result["generation"]})
        return {"project": PROFILE["title"], "examples": examples,
                "passed": sum(example["pass"] for example in examples)}
