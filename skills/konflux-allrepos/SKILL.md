---
name: konflux-allrepos
description: The konflux configuration group, all-repositories variant — every target repository is its own knowledge source, read every run, instead of curated architecture repositories. Read by the repository resolver and the decomposer (fullsend ADR 0184).
version: 1
group: konflux
sources:
  - id: agent-plugins
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - README.md
    role: architecture
  - id: agentready-scores
    url: https://github.com/konflux-ci/agentready-scores
    ref: main
    paths:
      - README.md
    role: architecture
  - id: application-api
    url: https://github.com/konflux-ci/application-api
    ref: main
    paths:
      - README.md
    role: architecture
  - id: architecture
    url: https://github.com/konflux-ci/architecture
    ref: main
    paths:
      - README.md
    role: architecture
  - id: build-definitions
    url: https://github.com/konflux-ci/build-definitions
    ref: main
    paths:
      - README.md
    role: architecture
  - id: build-pipeline-tasks
    url: https://github.com/konflux-ci/build-pipeline-tasks
    ref: main
    paths:
      - README.md
    role: architecture
  - id: build-service
    url: https://github.com/konflux-ci/build-service
    ref: main
    paths:
      - README.md
    role: architecture
  - id: build-tasks-dockerfiles
    url: https://github.com/konflux-ci/build-tasks-dockerfiles
    ref: main
    paths:
      - README.md
    role: architecture
  - id: build-trusted-artifacts
    url: https://github.com/konflux-ci/build-trusted-artifacts
    ref: main
    paths:
      - README.md
    role: architecture
  - id: buildah-container
    url: https://github.com/konflux-ci/buildah-container
    ref: main
    paths:
      - README.md
    role: architecture
  - id: caching
    url: https://github.com/konflux-ci/caching
    ref: main
    paths:
      - README.md
    role: architecture
  - id: capo
    url: https://github.com/konflux-ci/capo
    ref: main
    paths:
      - README.md
    role: architecture
  - id: ci-terraform-runner
    url: https://github.com/konflux-ci/ci-terraform-runner
    ref: main
    paths:
      - README.md
    role: architecture
  - id: clair-in-ci-db
    url: https://github.com/konflux-ci/clair-in-ci-db
    ref: main
    paths:
      - README.md
    role: architecture
  - id: cluster-template-charts
    url: https://github.com/konflux-ci/cluster-template-charts
    ref: main
    paths:
      - README.md
    role: architecture
  - id: community
    url: https://github.com/konflux-ci/community
    ref: main
    paths:
      - README.md
    role: architecture
  - id: community-catalog
    url: https://github.com/konflux-ci/community-catalog
    ref: development
    paths:
      - README.md
    role: architecture
  - id: community-operators-prod
    url: https://github.com/konflux-ci/community-operators-prod
    ref: main
    paths:
      - README.md
    role: architecture
  - id: coverage-dashboard
    url: https://github.com/konflux-ci/coverage-dashboard
    ref: main
    paths:
      - README.md
    role: architecture
  - id: coverport
    url: https://github.com/konflux-ci/coverport
    ref: main
    paths:
      - README.md
    role: architecture
  - id: crossplane-components
    url: https://github.com/konflux-ci/crossplane-components
    ref: main
    paths:
      - README.md
    role: architecture
  - id: crossplane-control-plane
    url: https://github.com/konflux-ci/crossplane-control-plane
    ref: main
    paths:
      - README.md
    role: architecture
  - id: deptriage
    url: https://github.com/konflux-ci/deptriage
    ref: main
    paths:
      - README.md
    role: architecture
  - id: devlake
    url: https://github.com/konflux-ci/devlake
    ref: main
    paths:
      - README.md
    role: architecture
  - id: dex
    url: https://github.com/konflux-ci/dex
    ref: main
    paths:
      - README.md
    role: architecture
  - id: diffused
    url: https://github.com/konflux-ci/diffused
    ref: main
    paths:
      - README.md
    role: architecture
  - id: docs
    url: https://github.com/konflux-ci/docs
    ref: main
    paths:
      - README.md
    role: architecture
  - id: e2e-tests
    url: https://github.com/konflux-ci/e2e-tests
    ref: main
    paths:
      - README.md
    role: architecture
  - id: etcd-shield
    url: https://github.com/konflux-ci/etcd-shield
    ref: main
    paths:
      - README.md
    role: architecture
  - id: external-secrets-operator
    url: https://github.com/konflux-ci/external-secrets-operator
    ref: main
    paths:
      - README.md
    role: architecture
  - id: image-controller
    url: https://github.com/konflux-ci/image-controller
    ref: main
    paths:
      - README.md
    role: architecture
  - id: image-rbac-proxy
    url: https://github.com/konflux-ci/image-rbac-proxy
    ref: main
    paths:
      - README.md
    role: architecture
  - id: integration-examples
    url: https://github.com/konflux-ci/integration-examples
    ref: main
    paths:
      - README.md
    role: architecture
  - id: integration-service
    url: https://github.com/konflux-ci/integration-service
    ref: main
    paths:
      - README.md
    role: architecture
  - id: integration-service-utils
    url: https://github.com/konflux-ci/integration-service-utils
    ref: main
    paths:
      - README.md
    role: architecture
  - id: internal-services
    url: https://github.com/konflux-ci/internal-services
    ref: main
    paths:
      - README.md
    role: architecture
  - id: java-pipelines
    url: https://github.com/konflux-ci/java-pipelines
    ref: main
    paths:
      - README.md
    role: architecture
  - id: kargo
    url: https://github.com/konflux-ci/kargo
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-build-cli
    url: https://github.com/konflux-ci/konflux-build-cli
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-ci
    url: https://github.com/konflux-ci/konflux-ci
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-ci-github-io
    url: https://github.com/konflux-ci/konflux-ci.github.io
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-clamav
    url: https://github.com/konflux-ci/konflux-clamav
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-devlake-dashboards
    url: https://github.com/konflux-ci/konflux-devlake-dashboards
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-devlake-mcp
    url: https://github.com/konflux-ci/konflux-devlake-mcp
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-lightspeed
    url: https://github.com/konflux-ci/konflux-lightspeed
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-operator-tasks
    url: https://github.com/konflux-ci/konflux-operator-tasks
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-operator-trusted-sources
    url: https://github.com/konflux-ci/konflux-operator-trusted-sources
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-sast-tasks
    url: https://github.com/konflux-ci/konflux-sast-tasks
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-test
    url: https://github.com/konflux-ci/konflux-test
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-test-tasks
    url: https://github.com/konflux-ci/konflux-test-tasks
    ref: main
    paths:
      - README.md
    role: architecture
  - id: konflux-ui
    url: https://github.com/konflux-ci/konflux-ui
    ref: main
    paths:
      - README.md
    role: architecture
  - id: kueue-external-admission
    url: https://github.com/konflux-ci/kueue-external-admission
    ref: main
    paths:
      - README.md
    role: architecture
  - id: kyverno
    url: https://github.com/konflux-ci/kyverno
    ref: main
    paths:
      - README.md
    role: architecture
  - id: loadtest
    url: https://github.com/konflux-ci/loadtest
    ref: main
    paths:
      - README.md
    role: architecture
  - id: maven-lockfile
    url: https://github.com/konflux-ci/maven-lockfile
    ref: develop
    paths:
      - README.md
    role: architecture
  - id: mintmaker
    url: https://github.com/konflux-ci/mintmaker
    ref: main
    paths:
      - README.md
    role: architecture
  - id: mintmaker-osv-database
    url: https://github.com/konflux-ci/mintmaker-osv-database
    ref: main
    paths:
      - README.md
    role: architecture
  - id: mintmaker-presets
    url: https://github.com/konflux-ci/mintmaker-presets
    ref: main
    paths:
      - README.md
    role: architecture
  - id: mintmaker-renovate-image
    url: https://github.com/konflux-ci/mintmaker-renovate-image
    ref: main
    paths:
      - README.md
    role: architecture
  - id: mintmaker-schedule-calculator
    url: https://github.com/konflux-ci/mintmaker-schedule-calculator
    ref: main
    paths:
      - README.md
    role: architecture
  - id: mobster
    url: https://github.com/konflux-ci/mobster
    ref: main
    paths:
      - README.md
    role: architecture
  - id: multi-arch
    url: https://github.com/konflux-ci/multi-arch
    ref: main
    paths:
      - README.md
    role: architecture
  - id: multi-platform-controller
    url: https://github.com/konflux-ci/multi-platform-controller
    ref: main
    paths:
      - README.md
    role: architecture
  - id: namespace-lister
    url: https://github.com/konflux-ci/namespace-lister
    ref: main
    paths:
      - README.md
    role: architecture
  - id: notification-service
    url: https://github.com/konflux-ci/notification-service
    ref: main
    paths:
      - README.md
    role: architecture
  - id: oauth2-proxy
    url: https://github.com/konflux-ci/oauth2-proxy
    ref: main
    paths:
      - README.md
    role: architecture
  - id: olm-operator-konflux-sample
    url: https://github.com/konflux-ci/olm-operator-konflux-sample
    ref: main
    paths:
      - README.md
    role: architecture
  - id: operator-foundry
    url: https://github.com/konflux-ci/operator-foundry
    ref: main
    paths:
      - README.md
    role: architecture
  - id: operator-toolkit
    url: https://github.com/konflux-ci/operator-toolkit
    ref: main
    paths:
      - README.md
    role: architecture
  - id: perfscale
    url: https://github.com/konflux-ci/perfscale
    ref: main
    paths:
      - README.md
    role: architecture
  - id: pipeline-migration-tool
    url: https://github.com/konflux-ci/pipeline-migration-tool
    ref: main
    paths:
      - README.md
    role: architecture
  - id: pipeline-samples
    url: https://github.com/konflux-ci/pipeline-samples
    ref: main
    paths:
      - README.md
    role: architecture
  - id: pr-review-webhook
    url: https://github.com/konflux-ci/pr-review-webhook
    ref: main
    paths:
      - README.md
    role: architecture
  - id: project-controller
    url: https://github.com/konflux-ci/project-controller
    ref: main
    paths:
      - README.md
    role: architecture
  - id: qe-tools
    url: https://github.com/konflux-ci/qe-tools
    ref: main
    paths:
      - README.md
    role: architecture
  - id: quality-dashboard
    url: https://github.com/konflux-ci/quality-dashboard
    ref: main
    paths:
      - README.md
    role: architecture
  - id: refinement
    url: https://github.com/konflux-ci/refinement
    ref: main
    paths:
      - README.md
    role: architecture
  - id: refresh-rpm-lockfiles
    url: https://github.com/konflux-ci/refresh-rpm-lockfiles
    ref: main
    paths:
      - README.md
    role: architecture
  - id: release-service
    url: https://github.com/konflux-ci/release-service
    ref: main
    paths:
      - README.md
    role: architecture
  - id: release-service-automations
    url: https://github.com/konflux-ci/release-service-automations
    ref: main
    paths:
      - README.md
    role: architecture
  - id: release-service-catalog
    url: https://github.com/konflux-ci/release-service-catalog
    ref: development
    paths:
      - README.md
    role: architecture
  - id: release-service-catalog-e2e-base
    url: https://github.com/konflux-ci/release-service-catalog-e2e-base
    ref: main
    paths:
      - README.md
    role: architecture
  - id: release-service-collectors
    url: https://github.com/konflux-ci/release-service-collectors
    ref: main
    paths:
      - README.md
    role: architecture
  - id: release-service-docs
    url: https://github.com/konflux-ci/release-service-docs
    ref: main
    paths:
      - README.md
    role: architecture
  - id: release-service-monitor
    url: https://github.com/konflux-ci/release-service-monitor
    ref: main
    paths:
      - README.md
    role: architecture
  - id: release-service-utils
    url: https://github.com/konflux-ci/release-service-utils
    ref: main
    paths:
      - README.md
    role: architecture
  - id: reverse-proxy
    url: https://github.com/konflux-ci/reverse-proxy
    ref: main
    paths:
      - README.md
    role: architecture
  - id: rpm-lockfile-prototype
    url: https://github.com/konflux-ci/rpm-lockfile-prototype
    ref: main
    paths:
      - README.md
    role: architecture
  - id: rpmbuild-pipeline
    url: https://github.com/konflux-ci/rpmbuild-pipeline
    ref: main
    paths:
      - README.md
    role: architecture
  - id: rpmbuild-pipeline-environment-container
    url: https://github.com/konflux-ci/rpmbuild-pipeline-environment-container
    ref: main
    paths:
      - README.md
    role: architecture
  - id: rpmbuild-pipeline-monorepo-mock-config-test
    url: https://github.com/konflux-ci/rpmbuild-pipeline-monorepo-mock-config-test
    ref: main
    paths:
      - README.md
    role: architecture
  - id: rpmbuild-pipeline-test-sources
    url: https://github.com/konflux-ci/rpmbuild-pipeline-test-sources
    ref: main
    paths:
      - README.md
    role: architecture
  - id: sample-component-golang
    url: https://github.com/konflux-ci/sample-component-golang
    ref: main
    paths:
      - README.md
    role: architecture
  - id: sample-component-golang-updater
    url: https://github.com/konflux-ci/sample-component-golang-updater
    ref: main
    paths:
      - README.md
    role: architecture
  - id: segment-bridge
    url: https://github.com/konflux-ci/segment-bridge
    ref: main
    paths:
      - README.md
    role: architecture
  - id: smee-sidecar
    url: https://github.com/konflux-ci/smee-sidecar
    ref: main
    paths:
      - README.md
    role: architecture
  - id: sprayproxy
    url: https://github.com/konflux-ci/sprayproxy
    ref: main
    paths:
      - README.md
    role: architecture
  - id: support
    url: https://github.com/konflux-ci/support
    ref: main
    paths:
      - README.md
    role: architecture
  - id: task-repo-shared-ci
    url: https://github.com/konflux-ci/task-repo-shared-ci
    ref: main
    paths:
      - README.md
    role: architecture
  - id: task-runner
    url: https://github.com/konflux-ci/task-runner
    ref: main
    paths:
      - README.md
    role: architecture
  - id: tekton-integration-catalog
    url: https://github.com/konflux-ci/tekton-integration-catalog
    ref: main
    paths:
      - README.md
    role: architecture
  - id: tekton-kueue
    url: https://github.com/konflux-ci/tekton-kueue
    ref: main
    paths:
      - README.md
    role: architecture
  - id: tekton-tools
    url: https://github.com/konflux-ci/tekton-tools
    ref: main
    paths:
      - README.md
    role: architecture
  - id: test-data-sast
    url: https://github.com/konflux-ci/test-data-sast
    ref: main
    paths:
      - README.md
    role: architecture
  - id: testrepo
    url: https://github.com/konflux-ci/testrepo
    ref: main
    paths:
      - README.md
    role: architecture
  - id: testrepo-updater
    url: https://github.com/konflux-ci/testrepo-updater
    ref: main
    paths:
      - README.md
    role: architecture
  - id: tools
    url: https://github.com/konflux-ci/tools
    ref: main
    paths:
      - README.md
    role: architecture
  - id: zot
    url: https://github.com/konflux-ci/zot
    ref: main
    paths:
      - README.md
    role: architecture
  # Ownership breadth: teams and one-line clarifications for every
  # repository, from the Konflux team's own skill.
  - id: ownership
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - skills/red-hat-konflux-teams/
    role: architecture
  # Jira component -> repository keys (Phase 1 hints), generated upstream
  # from the same ownership data.
  - id: mapping
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - skills/red-hat-konflux-teams/references/component-repositories.yaml
    role: mapping
  # The approved repository inventory: every resolved repository must
  # appear here.
  - id: inventory
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - skills/red-hat-konflux-teams/references/repositories.yaml
    role: inventory
# Repository keys are bare repository names; namespace and name come from
# each entry's single-element lineage. No release directories: no `release`
# block, no {release} token.
repository_data:
  source: ownership
  path: skills/red-hat-konflux-teams/references/component-map.json
  host: github.com
  preferred_org: konflux-ci
---

# The konflux configuration group — all-repositories variant

One group, 108 knowledge sources: every target repository, plus the
ownership data. Where the sibling `konflux-group` skill reads curated
architecture repositories, this variant makes the repositories themselves
the architecture context — fetched fresh every run, so evidence is always
ground truth from the code, not a curated copy. Both the resolver and the
decomposer read this skill.

## The repository sources

**Search all of them, every time.** When resolving a repository or
validating whether a component is in the platform, do not settle for a
hint or a one-line summary: consult the repository sources directly —
the README of every candidate repository — and when unsure, search
across all of them. Hints and clarifications are starting points; the
READMEs, written by the code owners, are the evidence. This is the
difference between this variant and a curated-corpus group: nothing is
pre-digested, so the agent must go and look, every run.

Each of the 108 target repositories is its own source; its
`README.md` is what it says it is — the repository's own statement of
its purpose, written by its maintainers. Evidence cited from a README is
evidence from the code owners themselves.

Seven repositories had no `README.md` at the last check
(multi-platform-controller, pr-review-webhook, release-service-automations,
release-service-catalog-e2e-base, release-service-docs,
rpmbuild-pipeline-monorepo-mock-config-test, support): their snapshots
are empty, and assignments for them must cite the ownership data instead.
`multi-arch-konflux-sample` is absent from the sources: the repository no
longer exists.

**What "in platform" means here:** a component is in the platform if its
repository is one of the declared sources — the same list as the approved
inventory. A repository not in the sources is new work, not missing
documentation.

## The ownership source

`konflux-ci/agent-plugins` carries, in
`skills/red-hat-konflux-teams/`, every repository's owning team and a
one-line clarification, plus the generated references (component map,
repository inventory, component-to-repository hints). Use it for teams
and one-liners; use the READMEs for depth.

## Repository keys

Repository keys are bare repository names; all of them live in the
`konflux-ci` organization directly. The component map records each as a
single-element lineage.

## The mapping source

`component-repositories.yaml` maps a Jira component to candidate
repository keys. Hints only: the resolver's second phase confirms or
overrides every entry against the repository READMEs and the ownership
data.

## The tracker

KONFLUX has no URL-type field, so this group declares none: no `jira`
section. Until a publication decision is made, a repository-mode run of
this group stops at submission with an explicit error rather than
writing a wrong-shaped field.
