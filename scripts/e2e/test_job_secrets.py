"""Job secrets vault + one-shot delivery, end to end (TO_DO.jobs_scheduling 7.3).

Scenario (admin journey, no plaintext ever displayed — P6):
1. API fixture: create a job secret `zz-e2e-job-secret` with a random-looking
   plaintext, link it to the job type `demo.sleep`.
2. API invariant: GET /job-secrets and the link matrix NEVER contain the
   plaintext (only name/metadata).
3. Submit a demo.sleep job — the `local-worker` compose profile claims it and
   pulls its credentials one-shot (POST /jobs/{id}/credentials) → the audit
   must contain `secret_delivered`, the persisted result/log must NOT contain
   the plaintext (scrubbed, chantier 8).
4. Browser: /job-secrets lists the secret with the plaintext nowhere in the
   DOM; /workers shows the seeded worker online; /jobs shows the job
   succeeded with a log button.
5. Cleanup in finally: unlink + delete the zz secret.

Requires the stack running WITH the local-worker profile:
    docker compose --profile local-worker up -d --build
"""

import json
import time

from _e2e import api, check, cleanup_delete, login_token, nav, run

SECRET_NAME = "zz-e2e-job-secret"
PLAINTEXT = "zz-e2e-plaintext-7f3a9c-DO-NOT-LEAK"


def test(page) -> None:
    tok = login_token()

    # --- API fixtures -----------------------------------------------------
    secret = api("POST", "/job-secrets",
                 {"name": SECRET_NAME,
                  "description": "zz e2e fixture — delete me",
                  "secret": PLAINTEXT},
                 tok=tok)
    link = api("POST", "/job-secret-links",
               {"job_type": "demo.sleep", "secret_id": secret["id"]},
               tok=tok)
    try:
        # P6: no admin endpoint ever returns the plaintext
        body = json.dumps(api("GET", "/job-secrets", tok=tok))
        body += json.dumps(api("GET", "/job-secret-links", tok=tok))
        check("API never returns the plaintext", PLAINTEXT not in body, True)

        # --- run a demo job through the worker ----------------------------
        job = api("POST", "/jobs",
                  {"job_type": "demo.sleep", "params": {"seconds": 0.5}},
                  tok=tok)
        status = None
        deadline = time.time() + 90
        while time.time() < deadline:
            status = api("GET", f"/jobs/{job['id']}", tok=tok)["status"]
            if status in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(2)
        check("demo.sleep claimed by the local worker and succeeded",
              status, "succeeded")

        # NB: the audit endpoint caps `limit` at 1000 (422 above that).
        actions = [r["action"] for r in api("GET", "/audit?limit=1000", tok=tok)]
        check("audit contains secret_delivered", "secret_delivered" in actions, True)

        # the persisted outcome must be scrubbed (chantier 8)
        outcome = json.dumps(api("GET", f"/jobs/{job['id']}", tok=tok))
        try:
            log = api("GET", f"/jobs/{job['id']}/log", tok=tok)
            outcome += json.dumps(log)
        except Exception:
            pass  # no log for this handler — fine, the result check stands
        check("plaintext absent from persisted result/log",
              PLAINTEXT not in outcome, True)

        # --- browser: /job-secrets ----------------------------------------
        nav(page, "/job-secrets")
        check("job-secrets page title",
              page.evaluate(
                  "() => document.querySelector('.page-title').textContent"),
              "Secrets de jobs")
        page.wait_for_timeout(1500)
        check("secret row visible in the table",
              page.evaluate(
                  """() => [...document.querySelectorAll('tbody tr')]
                      .some(r => r.textContent.includes('zz-e2e-job-secret'))"""),
              True)
        check("plaintext nowhere in the page DOM",
              PLAINTEXT not in page.content(), True)

        # --- browser: /workers shows the seeded worker online -------------
        nav(page, "/workers")
        page.wait_for_timeout(1500)
        check("workers page title",
              page.evaluate(
                  "() => document.querySelector('.page-title').textContent"),
              "Workers")
        check("seeded local worker listed as online",
              page.evaluate(
                  """() => [...document.querySelectorAll('tbody tr')]
                      .some(r => r.textContent.includes('local-worker')
                              && /en ligne|online/.test(r.textContent))"""),
              True)

        # --- browser: /jobs shows the succeeded job ------------------------
        nav(page, "/jobs")
        page.wait_for_timeout(1500)
        # /jobs is a kanban: each status column has a header row with the
        # status label ("Réussi"…) and holds .card elements. The card shows
        # "#<id>" — find it by job id, walk up to its column, check header.
        check("demo job card sits in the succeeded column",
              page.evaluate(
                  """(jid) => {
                      const card = [...document.querySelectorAll('.card')]
                          .find(c => c.textContent.includes('#' + jid));
                      if (!card) return false;
                      let el = card.parentElement;
                      while (el && el !== document.body) {
                          const head = el.querySelector(':scope > .nicegui-row');
                          if (head && /réussi|success|running|en cours|queued|file|failed|échou|cancelled|annul/i
                                  .test(head.textContent)) {
                              return /réussi|success/i.test(head.textContent);
                          }
                          el = el.parentElement;
                      }
                      return false;
                  }""", job["id"]),
              True)
    finally:
        cleanup_delete(f"/job-secret-links/{link['id']}", tok)
        cleanup_delete(f"/job-secrets/{secret['id']}", tok)


if __name__ == "__main__":
    run(test)
