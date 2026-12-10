#!/usr/bin/env python3
"""Make the lab API hold exactly what intent.yaml says.

    python3 sync.py intent.yaml --dry-run   # validate against the YANG model, print the plan, change nothing
    python3 sync.py intent.yaml             # validate, plan, apply, then read back and verify

Week 8: the YANG model (wic2005-intent.yang) is the gate. validate() runs FIRST, before credentials
are read or any request is sent. An invalid intent stops here: no plan, no API request.

Environment: LAB_API_URL (default http://api:8000), LAB_USERNAME, LAB_PASSWORD.
No token or password is written in this file.
"""
import argparse
import os
import sys
import time
import uuid

import yaml

from validate import validate

API = os.environ.get("LAB_API_URL", "http://api:8000").rstrip("/")
ACL_FIELDS = ("action", "src", "dst", "protocol", "port", "description")


def load_intent(path):
    """Read intent.yaml. The rules are enforced by the YANG model via validate(), not here."""
    with open(path) as f:
        return yaml.safe_load(f)


class Client:
    """Small API client: logs in again on 401, waits on 429, backs off on 503 and lost responses."""

    def __init__(self):
        import requests  # imported here so an invalid intent never needs the network library
        self.requests = requests
        self.s = requests.Session()
        self.token = None

    def login(self):
        user = os.environ.get("LAB_USERNAME")
        pw = os.environ.get("LAB_PASSWORD")
        if not user or not pw:
            sys.exit("Set LAB_USERNAME and LAB_PASSWORD in the environment.")
        r = self.s.post(f"{API}/api/v1/auth/token", json={"username": user, "password": pw}, timeout=10)
        r.raise_for_status()
        body = r.json()
        self.token = body.get("access_token") or body.get("token")

    def request(self, method, path, **kw):
        """Every request this script sends is safe to retry: GET, PUT and DELETE are idempotent,
        and every POST carries an Idempotency-Key."""
        url = path if path.startswith("http") else f"{API}{path}"
        headers = dict(kw.pop("headers", {}))
        for attempt in range(8):
            if self.token is None:
                self.login()
            headers["Authorization"] = f"Bearer {self.token}"
            try:
                r = self.s.request(method, url, headers=headers, timeout=10, **kw)
            except (self.requests.ConnectionError, self.requests.Timeout):
                time.sleep(min(0.5 * 2 ** attempt, 8))  # lost response: back off, then retry
                continue
            if r.status_code == 401:  # token expired: log in again
                self.token = None
                continue
            if r.status_code == 429:  # rate limited: wait as told
                time.sleep(float(r.headers.get("Retry-After", 1)))
                continue
            if r.status_code == 503:  # temporarily unavailable: back off
                time.sleep(min(0.5 * 2 ** attempt, 8))
                continue
            return r
        raise RuntimeError(f"{method} {path} kept failing")

    def get_all(self, path):
        """GET every page of a list endpoint."""
        items, url = [], path
        while url:
            r = self.request("GET", url)
            r.raise_for_status()
            body = r.json()
            if isinstance(body, list):
                items += body
                url = r.links.get("next", {}).get("url")
            else:
                items += body.get("items") or body.get("results") or body.get("data") or []
                url = body.get("next")
        return items


def acl_key(entry):
    """One comparable tuple per ACL entry; protocol defaults to 'any', a missing port is None."""
    e = dict(entry)
    e.setdefault("protocol", "any")
    e.setdefault("port", None)
    return tuple(e.get(k) for k in ACL_FIELDS)


def make_plan(c, intent):
    plan = []
    want_vlans = {v["id"]: v["name"] for v in intent["vlans"]}
    have_vlans = {v["id"]: v["name"] for v in c.get_all("/api/v1/vlans") if v["id"] != 1}
    for vid, name in sorted(want_vlans.items()):
        if vid not in have_vlans:
            plan.append(("create vlan", vid, name))
        elif have_vlans[vid] != name:
            plan.append(("rename vlan", vid, name))
    for vid in sorted(set(have_vlans) - set(want_vlans)):
        plan.append(("delete vlan", vid, have_vlans[vid]))

    want_acl = {acl_key(e): e for e in intent["acl"]}
    have_acl = {acl_key(e): e for e in c.get_all("/api/v1/acl/entries")}
    for k, e in want_acl.items():
        if k not in have_acl:
            plan.append(("create acl", e["description"], e))
    for k, e in have_acl.items():
        if k not in want_acl:
            plan.append(("delete acl", e.get("id"), e))
    return plan


def apply(c, plan):
    for op, ident, data in plan:
        if op in ("create vlan", "rename vlan"):
            r = c.request("PUT", f"/api/v1/vlans/{ident}", json={"id": ident, "name": data})
        elif op == "delete vlan":
            r = c.request("DELETE", f"/api/v1/vlans/{ident}")
        elif op == "create acl":
            body = {k: v for k, v in data.items() if k in ACL_FIELDS}
            # Same entry -> same key, so a retried or repeated POST cannot create a duplicate.
            key = str(uuid.uuid5(uuid.NAMESPACE_URL, repr(acl_key(data))))
            r = c.request("POST", "/api/v1/acl/entries", json=body, headers={"Idempotency-Key": key})
        else:  # delete acl
            r = c.request("DELETE", f"/api/v1/acl/entries/{ident}")
        print(f"  {op} {ident}: HTTP {r.status_code}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("intent")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    # The gate: the model decides, before credentials are read or any request is sent.
    ok, msg = validate(a.intent)
    if not ok:
        print(f"REJECTED by the YANG model: {a.intent}")
        print(msg)
        print("No plan made, no API request sent.")
        return 1

    intent = load_intent(a.intent)
    c = Client()
    plan = make_plan(c, intent)
    print(f"Plan ({len(plan)} change{'s' if len(plan) != 1 else ''}):")
    for op, ident, _ in plan:
        print(f"  {op} {ident}")
    if a.dry_run or not plan:
        return 0

    apply(c, plan)
    left = make_plan(c, intent)
    print("VERIFIED: API matches the intent." if not left else f"MISMATCH: {len(left)} change(s) still needed.")
    return 0 if not left else 1


if __name__ == "__main__":
    sys.exit(main())