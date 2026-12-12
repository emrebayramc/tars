---
name: mobile_app_validation
trigger: mobile application implementation, Android visual QA, iOS visual QA, app design validation
description: Validate mobile UI on the target runtime and deliver verifiable code without treating unit tests as visual proof.
---

# Mobile App Validation

Use this for implementation or design validation of a mobile application.
Follow the selected platform's workspace guidance for commands and tooling.

1. Separate implementation, functional checks, and visual validation into
   independently verifiable steps. A passing build or widget test is not a
   screenshot of the running app.
2. Inspect the current device or emulator readiness and available storage
   before a resource-intensive launch. If a previous attempt established a
   blocker, compare a fresh observation against that prerequisite. Do not
   repeat a failed launch without evidence that conditions changed.
3. When a target runtime is available, inspect the actual app at representative
   screen sizes and states. Check rendered assets, navigation, text fit,
   contrast, and loading/error states; retain screenshots as evidence for visual
   claims. A platform preview is not proof of Android or iOS rendering.
4. If the target runtime remains unavailable, complete feasible code and
   functional checks, leave visual validation as a blocked step with its
   observed reason, and report the unverified design honestly.
5. For a new project intended as a coding-agent handoff, establish whether
   version control is present. When repository setup is within the authorized
   execution scope, preserve existing files and create a verifiable baseline;
   never claim a branch, commit, remote, or PR that does not exist.
