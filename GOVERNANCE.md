# TARS governance

This page explains who can do what in the TARS project, how people take on
more responsibility, and how decisions get made. The people who currently
hold each role are listed in [`MAINTAINERS.md`](MAINTAINERS.md).

TARS is small and maintained on a best-effort basis. These rules are meant to
stay light while the project is small and to grow with it. They will change as
the project does, through the process at the end of this page.

## Roles

| Role | What they do | GitHub access |
|---|---|---|
| Contributor | Opens issues, joins discussions, sends pull requests | None needed |
| Triager | Labels, deduplicates and closes issues; asks reporters for details | Triage |
| Committer | Reviews and merges pull requests | Write |
| Maintainer | Owns an area of the code, shapes the roadmap, cuts releases | Maintain |
| Project lead | Final say on decisions and on who holds each role | Admin |

Anyone who follows the [code of conduct](CODE_OF_CONDUCT.md) is a
contributor. Every other role is earned by doing the work first and is
granted by invitation.

## Taking on more responsibility

### Triager

Someone who has helped in issues and discussions for about a month, answering
questions, reproducing bugs and pointing out duplicates, can be invited to
triage. Any committer or maintainer can suggest it.

### Committer

A committer is trusted to judge other people's code. Typical signs:

- around five substantial merged pull requests over two months or more;
- useful reviews on other people's pull requests;
- a good working knowledge of [`AGENTS.md`](AGENTS.md) and the design
  principles in [`CONTRIBUTING.md`](CONTRIBUTING.md).

These are guidelines, not a checklist. Quality of judgment matters more than
the number of pull requests.

### Maintainer

A maintainer has been a committer for a while and has taken ownership of an
area: they review most of its changes, keep its docs current and make its
design calls. Maintainers are listed in `MAINTAINERS.md` with their area.

### How someone is invited

1. A committer or maintainer nominates the person by writing to the project
   lead privately, with links to their work.
2. The maintainers have one week to raise concerns. Nominations are discussed
   privately so that a declined nomination embarrasses no one.
3. If no one objects, the project lead sends the invitation.
4. Before access is granted, the new committer or maintainer turns on
   two-factor authentication for their GitHub account and reads
   [`SECURITY.md`](SECURITY.md).
5. They open a pull request adding themselves to `MAINTAINERS.md`.

## Reviews and merging

- Every change reaches `main` through a pull request. Nobody, the project
  lead included, pushes to `main` directly.
- A pull request needs one approving review from a committer or maintainer
  who is not its author, and passing CI.
- Paths listed in [`.github/CODEOWNERS`](.github/CODEOWNERS) also need a
  review from their code owner. These cover workflows, release and
  distribution, credentials, authentication and command execution.
- Reviewers judge a change by the design principles in `CONTRIBUTING.md`.
  "It works" is necessary but not sufficient.
- Prefer squash merges with a clear, imperative commit message.

While the project lead is the only committer, they may merge their own pull
requests once CI passes, and code-owner review does not apply to them. This
exception ends when the first committer joins; from then on, the project
lead's pull requests need a review like anyone else's.

## Decisions

Most decisions happen in pull requests and issues, by **lazy consensus**: a
proposal goes ahead unless a committer or maintainer objects within three
working days. An objection should say what would resolve it.

Some changes need a written proposal first, opened as a GitHub Discussion and
left open for at least a week:

- a new runtime, agent mode or always-loaded prompt component;
- a new model provider, or dropping one;
- a breaking change to configuration, the API or stored data;
- a new dependency with a non-permissive license, or any license change;
- changes to this page.

If people still disagree after discussion, the project lead decides and
explains why in the discussion.

## Releases

Releases are cut by maintainers or the project lead with the Distribute
workflow. Signing and notarization secrets are held in a protected
environment that only the project lead can approve.

## Stepping back

People's time changes, and that is fine.

- Anyone can step back at any time by opening a pull request that moves them
  to the emeritus section of `MAINTAINERS.md`.
- After six months without reviews, merges or commits, the project lead will
  ask a triager, committer or maintainer whether they want to stay active.
  After twelve months they move to emeritus.
- Moving to emeritus removes repository access. It is not a judgment; anyone
  who returns can be reinstated quickly, without a new nomination.

Access can also be removed for breaking the code of conduct or misusing
access, by decision of the project lead.

## Changing this page

Open a pull request with the change and a GitHub Discussion that links to it.
It is merged after one week if no maintainer objects and the project lead
approves.
