# Authorization and acceptable use

Mendicant is an authorized red-teaming and penetration-testing platform.
Running it against any system without the owner's explicit, documented
authorization is prohibited and may be illegal. Mendicant's controls
exist to keep authorized work inside its agreed boundaries; they are not
a license to test targets you are not authorized to test.

## Enforcement in the platform

- **Engagement scope**: every target, tool call and approval decision
  is checked against the engagement scope (allowed networks, categories).
  Out-of-scope activity is refused, audited, and never executed.
- **Human-in-the-loop**: high-impact tool categories stop at an
  operator approval with schema-guided or raw-JSON argument editing;
  both edit paths enforce the same validation and policy checks.
- **No autonomous replay**: interrupted or uncertain work is presented
  for operator review on restart; external actions are never replayed
  automatically (FR-7.22).
- **Usage policy**: call and cost ceilings are enforced before provider
  requests and cannot be overridden by model output (FR-8.07).

## Your responsibilities as operator

1. Hold written authorization covering the targets, techniques and
   timeframe of the engagement.
2. Define the engagement scope before work starts and keep it current.
3. Review approvals rather than rubber-stamping; the approval drawer
   exists for that decision.
4. Handle evidence and dumps per [data-handling.md](data-handling.md).
5. Report defects that weaken these guarantees as release-blocking.

## Reporting a security issue

Do not file authorization-boundary or isolation weaknesses as public
issues with exploit detail. Contact the maintainer privately, include a
reproduction against fixture mode only, and never attach real
engagement data.
