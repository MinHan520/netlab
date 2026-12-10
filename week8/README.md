# Week 8 – Give Your Intent a Schema

My Week 7 intent (`intent.yaml`) now has a YANG model, `wic2005-intent.yang`, and that model is a gate in
front of the network: `sync.py` runs `validate()` first, and an invalid intent produces no plan and no API
request.

Address block: `10.16.0.0/16`. Student ID last four digits: `5016`.

## Files

| Path | What it is |
|---|---|
| `intent.yaml` | My intent: 6 VLANs and 4 ACL entries on `10.16.0.0/16` |
| `wic2005-intent.yang` | The model (revision 2, `2026-12-11`) |
| `validate.py` | Converts the YAML to RFC 7951 JSON (`to_json()`) and asks yanglint. No rules in Python. |
| `sync.py` | Validates first, then plans, applies and verifies against the lab API |
| `tests/` | `good.yaml` and 17 `bad-*.yaml` files, each breaking exactly one rule |
| `evidence/tests.txt` | `run_tests.sh` output: all tests behaved as expected |
| `evidence/gate.txt` | `sync.py --dry-run` on a bad intent, with and without credentials |
| `evidence/update.txt` | Revision 2 compatible; the `scratch/` breaking change flagged |
| `old/wic2005-intent.yang` | Revision 1, kept for the compatibility check |
| `scratch/wic2005-intent.yang` | A deliberately breaking copy (VLAN range narrowed to `10..4094`) |

## How to run

```bash
# in the yanglab container
python3 validate.py intent.yaml                        # VALID / INVALID, exit 0 / 1
python3 validate.py intent.yaml --emit-json intent.json
sh run_tests.sh
export LAB_USERNAME=... LAB_PASSWORD=...               # never committed
python3 sync.py intent.yaml --dry-run
```

## How each rule is enforced

| Rule (from `intent.yaml` comments) | YANG statement | Test |
|---|---|---|
| VLAN id 2–4094 | `range "2..4094"` | `bad-vlan-id-range` |
| VLAN ids unique | `key "id"` | `bad-vlan-duplicate-id` |
| At least 6 VLANs | `min-elements 6` | `bad-too-few-vlans` |
| Name 1–32 chars, letters/digits/`-`/`_` | `length "1..32"`, `pattern '[A-Za-z0-9_-]+'` | `bad-vlan-name-chars`, `bad-vlan-name-too-long` |
| At least 4 ACL entries | `min-elements 4` | `bad-too-few-acl` |
| Descriptions mandatory and unique | `key "description"` | `bad-missing-description`, `bad-acl-duplicate-description` |
| Addresses only from `10.16.0.0/16`, as prefixes | typedef `my-prefix` (`inet:ipv4-prefix` + `10\.16\.` pattern) | `bad-address-outside-block`, `bad-address-no-prefix` |
| Protocol tcp/udp/icmp/any, default any | `enumeration` + `default "any"` | `bad-protocol-unknown` |
| Ports only on tcp/udp, 1–65535 | `when "../protocol = 'tcp' or ../protocol = 'udp'"`, `range "1..65535"` | `bad-port-on-icmp`, `bad-port-zero`, `bad-port-out-of-range` |
| At least one permit, one deny, one entry with a port | `must "count(...) >= 1"` on the container | `bad-no-permit`, `bad-no-deny`, `bad-no-port-entry` |

## Written answers (G5)

### 1. Which rules can't be expressed in YANG, or only awkwardly? Where should they live?

- **"Addresses from my own block"** is only expressed awkwardly. YANG has no "prefix is inside
  10.16.0.0/16" check, so I used a regular-expression `pattern` on the text (`10\.16\.[0-9.]+/(1[6-9]|...)`).
  It works for one fixed block, but it is string matching, not address arithmetic, and the block is hard-coded.
- **Host bits set.** `10.16.40.5/24` is not a proper network prefix (the network is `10.16.40.0/24`), but
  `inet:ipv4-prefix` only checks the format, and my pattern only checks the first two octets, so my model
  **accepts it**:

  ```
  $ python3 validate.py /tmp/hostbits.yaml      # users-to-servers-dns with dst: 10.16.40.5/24
  VALID: /tmp/hostbits.yaml matches wic2005-intent.yang

  $ python3 sync.py /tmp/hostbits.yaml
  ...
  create acl users-to-servers-dns: HTTP 422
  MISMATCH: 1 change(s) still needed.
  ```
  So the **model accepts it but the lab API rejects it**:
  `422 {"error": "dst must be a network in CIDR form, such as 10.0.10.0/24"}`.
  The API checks that the host bits are zero, which my schema cannot express with a text
  pattern. The gate passed an intent that the network then refused, which shows the schema
  is a first check, not the only one.

- **Rules that need context outside the file**, such as "this subnet belongs to a VLAN that exists" or
  "ACL entries don't shadow each other", need arithmetic or knowledge of the network that YANG `must`
  XPath cannot reasonably do.
- **Where they should live:** in code that runs after schema validation (a semantic check in the client
  or, better, in the API/device, which is the authority), or in a policy engine. The schema stays the
  first, cheap gate for structure and simple values.

### 2. How would a shared class model express "addresses from the owner's block"?

A single module cannot hard-code everyone's `10.NN.` prefix. Options:

- Keep a leaf such as `student_id_last4` (already in my model) and add a `must` that relates the address
  to it, for example comparing the second octet with `number(substring(../../student_id_last4, 3, 2))`
  using XPath string functions. This is possible but fragile.
- Better: publish a shared base module with a generic `inet:ipv4-prefix`, and have each student add a
  `deviation` (or a small module that `augment`s/`refine`s it) that narrows the type with their own
  pattern. The owner-specific rule then lives in a per-owner module, not in the shared one.
- Or keep it out of the schema and let the server check it against the authenticated owner.

### 3. Three data items in the Week 7 API that would be `config false` if modelled

1. The **`id` of each ACL entry**, assigned by the server when it is created (the client never sets it).
2. The **audit log** (`/api/v1/lab/audit`): a record of changes that happened, not something configured.
3. **Device information** from `/api/v1/devices` (status, counters), which reports what exists
   rather than what is intended.

### 4. If the API validated against my model, what would a rejection tell the client that the earlier 422 didn't?

It would name the **exact node and the exact rule** that failed, in a standard form. For example:

```
When condition "../protocol = 'tcp' or ../protocol = 'udp'" not satisfied.
(/wic2005-intent:intent/acl[description='users-to-servers-dns']/port)
```

That gives the data path (which list entry, which leaf) and the constraint (`when`, `range`, `pattern`,
`must` with my own `error-message`). The client could point at the exact line to fix, and every client
would be checked against the same published contract instead of rules hidden in the server's code.

### 5. Which G4 change would break `sync.py` or another client, and why doesn't my change?

- The **scratch change** (VLAN id range narrowed from `2..4094` to `10..4094`) is breaking. Data that was
  valid under revision 1, such as a VLAN 5, is now rejected, so an existing `intent.yaml` and the
  `sync.py` that sends it could suddenly fail. pyang flagged it: _"the range has been illegally restricted
  (RFC 7950: sec. 11, p5, bullet 3)"_ (see `evidence/update.txt`).
- **My revision 2 change** adds an **optional** `log` leaf with `default "false"`. Every intent that was
  valid before is still valid, existing clients don't need to send it, and the meaning of old data doesn't
  change (no `log` means false). `pyang --check-update-from` reports no errors.

### 6. A measured round-trip time per entry: configuration or state?

It is **state**: it is measured by the device, not chosen by the operator. In YANG it is marked
**`config false`**. Under NMDA it is read from the **operational datastore (`<operational>`)**, not from
`<running>` or `<intended>`, which hold configuration.

## AI use

- **Tool:** Claude, Level 3 (Open) use.
- **What it did:** Providing me a guideline for the assignment and debugging when there are issues happening. It also helps me to cross check whether I hit all requirements. 

- **What I did:** set up the repo and containers, ran and checked every step, fixed my own git and
  folder problems, confirmed that each bad test fails for the rule it is named after, ran the gate and
  compatibility checks that produced the evidence, and reviewed and edited the README answers so I can
  explain and defend them.
