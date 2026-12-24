---
name: konflux-allrepos
description: The konflux configuration group, all-repositories flavor — every target repository is fetched whole, every run, instead of curated architecture repositories. Read by the repository resolver and the decomposer (fullsend ADR 0184).
version: 1
group: konflux
sources:
  - id: agent-plugins
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - ".claude-plugin"
      - ".codecov.yml"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - "CLAUDE.md"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "SUBSCRIBING.md"
      - "docs"
      - "hack"
      - "pytest.ini"
      - "requirements.txt"
      - "skills"
      - "test"
    role: architecture
  - id: agentready-scores
    url: https://github.com/konflux-ci/agentready-scores
    ref: main
    paths:
      - ".github"
      - ".gitignore"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "runner"
      - "submissions"
    role: architecture
  - id: application-api
    url: https://github.com/konflux-ci/application-api
    ref: main
    paths:
      - ".github"
      - ".gitignore"
      - ".sonarcloud.properties"
      - ".tekton"
      - "CONTRIBUTING.md"
      - "DCO"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "api"
      - "config"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "license_header.txt"
      - "main.go"
      - "manifests"
    role: architecture
  - id: architecture
    url: https://github.com/konflux-ci/architecture
    ref: main
    paths:
      - ".editorconfig"
      - ".eleventy.js"
      - ".eleventyignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".vscode"
      - "ADR"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "_includes"
      - "_layouts"
      - "_templates"
      - "architecture"
      - "assets"
      - "diagrams"
      - "hack"
      - "package-lock.json"
      - "package.json"
      - "tools"
    role: architecture
  - id: build-definitions
    url: https://github.com/konflux-ci/build-definitions
    ref: main
    paths:
      - ".cruft.json"
      - ".cursor"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".sonarcloud.properties"
      - ".ta-ignore.yaml"
      - ".tekton"
      - ".yamllint"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.md"
      - "SECURITY.md"
      - "SHARED-CI.md"
      - "archived-tasks"
      - "external-task"
      - "hack"
      - "partners"
      - "pipelines"
      - "policies"
      - "renovate.json"
      - "stepactions"
      - "task"
      - "task-generator"
    role: architecture
  - id: build-pipeline-tasks
    url: https://github.com/konflux-ci/container-build-catalog
    ref: main
    paths:
      - ".cruft.json"
      - ".github"
      - ".gitignore"
      - ".tekton"
      - "CODEOWNERS"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "SHARED-CI.md"
      - "buildah-remote-generator"
      - "docs"
      - "e2e-tests"
      - "hack"
      - "pipeline-generator"
      - "pipelines"
      - "renovate.json"
      - "task"
    role: architecture
  - id: build-service
    url: https://github.com/konflux-ci/build-service
    ref: main
    paths:
      - ".claude"
      - ".codecov.yml"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci.yaml"
      - ".snyk"
      - ".sonarcloud.properties"
      - ".tekton"
      - "AGENTS.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "cmd"
      - "config"
      - "e2e-tests"
      - "export"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "internal"
      - "pkg"
      - "renovate.json"
      - "skills"
    role: architecture
  - id: build-tasks-dockerfiles
    url: https://github.com/konflux-ci/build-tasks-dockerfiles
    ref: main
    paths:
      - ".flake8"
      - ".github"
      - ".gitignore"
      - ".tekton"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "integration-tests"
      - "multi-platform-runner"
      - "pyproject.toml"
      - "renovate.json"
      - "source-container-build"
      - "update-infra-deployments-task-scripts-image"
    role: architecture
  - id: build-trusted-artifacts
    url: https://github.com/konflux-ci/build-trusted-artifacts
    ref: main
    paths:
      - ".codecov.yml"
      - ".github"
      - ".gitignore"
      - ".shellspec"
      - ".tekton"
      - "CODEOWNERS"
      - "Containerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "acceptance"
      - "create-oci.sh"
      - "entrypoint.sh"
      - "hack"
      - "oras_opts.sh"
      - "renovate.json"
      - "select-oci-auth.sh"
      - "spec"
      - "use-oci.sh"
    role: architecture
  - id: buildah-container
    url: https://github.com/konflux-ci/buildah-container
    ref: main
    paths:
      - ".github"
      - ".gitmodules"
      - ".tekton"
      - "CODEOWNERS"
      - "Containerfile.task"
      - "README.md"
      - "dockerfile-json"
      - "renovate.json"
      - "scripts"
    role: architecture
  - id: caching
    url: https://github.com/konflux-ci/caching
    ref: main
    paths:
      - ".claude"
      - ".cursor"
      - ".devcontainer"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci-lint-version"
      - ".golangci.yml"
      - ".hadolint.yaml"
      - ".mirrord"
      - ".tekton"
      - ".vscode"
      - "ADR"
      - "AGENTS.md"
      - "Containerfile"
      - "HERMETIC-BUILDS.md"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "artifacts.lock.yaml"
      - "caching"
      - "cmd"
      - "codecov.yml"
      - "container-entrypoint.sh"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "internal"
      - "magefile.go"
      - "rpms.in.yaml"
      - "rpms.lock.yaml"
      - "skills"
      - "squid"
      - "test-entrypoint.sh"
      - "test.Containerfile"
      - "tests"
      - "tools.go"
      - "ubi-10.repo"
    role: architecture
  - id: capo
    url: https://github.com/konflux-ci/capo
    ref: main
    paths:
      - ".claude"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".golangci.yaml"
      - ".goreleaser.yaml"
      - ".snyk"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "cmd"
      - "codecov.yml"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "governance.md"
      - "internal"
      - "magefile.go"
      - "pkg"
      - "skills"
      - "testdata"
    role: architecture
  - id: ci-terraform-runner
    url: https://github.com/konflux-ci/ci-terraform-runner
    ref: main
    paths:
      - ".containerignore"
      - ".gitignore"
      - ".tekton"
      - "CODEOWNERS"
      - "Containerfile"
      - "LICENSE"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.md"
      - "SECURITY.md"
      - "renovate.json"
    role: architecture
  - id: clair-in-ci-db
    url: https://github.com/konflux-ci/clair-in-ci-db
    ref: main
    paths:
      - ".agentready"
      - ".claude"
      - ".fullsend"
      - ".github"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "artifacts.lock.yaml"
      - "clair-config.yaml"
      - "epel.repo"
      - "integration-tests"
      - "rpms.in.yaml"
      - "rpms.lock.yaml"
      - "skills"
      - "utils.sh"
    role: architecture
  - id: cluster-template-charts
    url: https://github.com/konflux-ci/cluster-template-charts
    ref: main
    paths:
      - ".github"
      - ".yamllint"
      - "README.md"
      - "SECURITY.md"
      - "charts"
      - "k8s"
      - "renovate.json"
      - "test"
    role: architecture
  - id: community
    url: https://github.com/konflux-ci/community
    ref: main
    paths:
      - "ADRs.md"
      - "CODEOWNERS"
      - "CODE_OF_CONDUCT.md"
      - "LICENSE"
      - "LICENSING.md"
      - "README.md"
      - "SECURITY.md"
      - "governance.md"
      - "sigs"
    role: architecture
  - id: community-catalog
    url: https://github.com/konflux-ci/community-catalog
    ref: development
    paths:
      - ".fullsend"
      - ".github"
      - ".gitlint"
      - ".yamllint"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "OWNERS"
      - "README.md"
      - "SECURITY.md"
      - "pipelines"
      - "pull_request_template.md"
      - "tasks"
    role: architecture
  - id: community-operators-prod
    url: https://github.com/konflux-ci/community-operators-prod
    ref: main
    paths:
      - ".github"
      - ".gitignore"
      - "LICENSE"
      - "README.md"
      - "catalogs"
      - "config.yaml"
      - "docs"
      - "mkdocs.yml"
      - "operators"
    role: architecture
  - id: coverage-dashboard
    url: https://github.com/konflux-ci/coverage-dashboard
    ref: main
    paths:
      - ".github"
      - "CODEOWNERS"
      - "LICENSE"
      - "README.md"
      - "cmd"
      - "go.mod"
      - "go.sum"
      - "index.html"
      - "internal"
      - "repos"
    role: architecture
  - id: coverport
    url: https://github.com/fullsend-ai/coverport
    ref: main
    paths:
      - ".claude"
      - ".cursor"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".pr_agent.toml"
      - ".pre-commit-config.yaml"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "cli"
      - "codecov.yml"
      - "instrumentation"
      - "test"
    role: architecture
  - id: crossplane-components
    url: https://github.com/konflux-ci/crossplane-components
    ref: main
    paths:
      - ".containerignore"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitmodules"
      - ".tekton"
      - "AGENTS.md"
      - "Containerfile"
      - "LICENSE"
      - "NOTICE"
      - "README.md"
      - "SECURITY.md"
      - "build-helm"
      - "charts"
      - "core"
      - "functions"
      - "providers"
      - "renovate.json"
      - "skills"
    role: architecture
  - id: crossplane-control-plane
    url: https://github.com/konflux-ci/crossplane-control-plane
    ref: main
    paths:
      - ".claude"
      - ".cursor"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "config"
      - "crossplane"
      - "examples"
      - "renovate.json"
      - "scripts"
      - "skills"
    role: architecture
  - id: deptriage
    url: https://github.com/konflux-ci/deptriage
    ref: main
    paths:
      - ".github"
      - ".gitignore"
      - ".tekton"
      - "Containerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "action.yml"
      - "cmd"
      - "go.mod"
      - "go.sum"
      - "internal"
      - "openspec"
      - "prompt"
    role: architecture
  - id: devlake
    url: https://github.com/konflux-ci/devlake
    ref: main
    paths:
      - ".asf.yaml"
      - ".codespellrc"
      - ".cursor"
      - ".cursorrules"
      - ".devcontainer"
      - ".dockerignore"
      - ".editorconfig"
      - ".fullsend"
      - ".gitattributes"
      - ".github"
      - ".gitignore"
      - ".gitleaks.toml"
      - ".hadolint.yaml"
      - ".licenserc.yaml"
      - ".pr_agent.toml"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "DISCLAIMER"
      - "LICENSE"
      - "Makefile"
      - "NOTICE"
      - "README.md"
      - "backend"
      - "codecov.yml"
      - "config-ui"
      - "devops"
      - "docker-compose-custom-ca.yml"
      - "docker-compose-dev.yml"
      - "docker-compose-e2e-coverage.yml"
      - "docker-compose.datasources.yml"
      - "docs"
      - "e2e"
      - "env.example"
      - "grafana"
      - "resources"
      - "scripts"
    role: architecture
  - id: dex
    url: https://github.com/konflux-ci/dex
    ref: main
    paths:
      - ".gitmodules"
      - ".tekton"
      - "Containerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "dex"
      - "renovate.json"
    role: architecture
  - id: diffused
    url: https://github.com/konflux-ci/diffused
    ref: main
    paths:
      - ".claude"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".pr_agent.toml"
      - "AGENTS.md"
      - "CODEOWNERS"
      - "CONTAINER.md"
      - "Containerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "build-container.sh"
      - "codecov.yml"
      - "diffused"
      - "diffusedcli"
      - "docs"
      - "pyproject.toml"
      - "skills"
      - "tests"
      - "tox.ini"
    role: architecture
  - id: docs
    url: https://github.com/konflux-ci/docs
    ref: main
    paths:
      - ".claude"
      - ".github"
      - ".gitignore"
      - ".vale"
      - ".vale.ini"
      - ".vscode"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "NOTICE"
      - "README.md"
      - "SECURITY.md"
      - "antora-lunr-ui"
      - "antora-playbook.yml"
      - "antora.yml"
      - "api-gen"
      - "hack"
      - "modules"
      - "netlify.toml"
      - "package-lock.json"
      - "package.json"
    role: architecture
  - id: e2e-tests
    url: https://github.com/konflux-ci/e2e-tests
    ref: main
    paths:
      - ".codecov.yml"
      - ".dockerignore"
      - ".github"
      - ".gitignore"
      - ".golangci.yml"
      - ".sonarcloud.properties"
      - ".tekton"
      - ".vscode"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.md"
      - "SECURITY.md"
      - "cmd"
      - "default.env"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "integration-tests"
      - "mage"
      - "magefiles"
      - "pkg"
      - "templates"
      - "tests"
    role: architecture
  - id: etcd-shield
    url: https://github.com/konflux-ci/etcd-shield
    ref: main
    paths:
      - ".dockerignore"
      - ".github"
      - ".gitignore"
      - ".tekton"
      - ".yamllint.yaml"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.md"
      - "SECURITY.md"
      - "acceptance"
      - "cmd"
      - "codecov.yml"
      - "config"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "pkg"
      - "renovate.json"
      - "skills"
    role: architecture
  - id: image-controller
    url: https://github.com/konflux-ci/image-controller
    ref: main
    paths:
      - ".claude"
      - ".codecov.yml"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci.yaml"
      - ".sonarcloud.properties"
      - ".tekton"
      - "AGENTS.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "api"
      - "cmd"
      - "config"
      - "e2e-tests"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "internal"
      - "pkg"
      - "renovate.json"
      - "skills"
    role: architecture
  - id: image-rbac-proxy
    url: https://github.com/konflux-ci/image-rbac-proxy
    ref: main
    paths:
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitlint"
      - ".golangci.yml"
      - ".tekton"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "codecov.yml"
      - "deploy"
      - "go.mod"
      - "go.sum"
      - "main.go"
      - "pkg"
      - "renovate.json"
    role: architecture
  - id: integration-examples
    url: https://github.com/konflux-ci/integration-examples
    ref: main
    paths:
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "crd"
      - "devfile.yaml"
      - "examples"
      - "pipelineruns"
      - "pipelines"
      - "tasks"
    role: architecture
  - id: integration-service
    url: https://github.com/konflux-ci/integration-service
    ref: main
    paths:
      - ".agentready"
      - ".claude"
      - ".codegraph"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitleaks.toml"
      - ".gitlint"
      - ".golangci.yml"
      - ".pr_agent.toml"
      - ".snyk"
      - ".sonarcloud.properties"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "api"
      - "cache"
      - "cmd"
      - "codecov.yml"
      - "config"
      - "dist"
      - "docs"
      - "e2e-tests"
      - "git"
      - "gitops"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "helpers"
      - "integration-tests"
      - "internal"
      - "loader"
      - "pkg"
      - "release"
      - "renovate.json"
      - "skills"
      - "snapshot"
      - "status"
      - "tekton"
      - "vendor"
    role: architecture
  - id: integration-service-utils
    url: https://github.com/konflux-ci/integration-service-utils
    ref: main
    paths:
      - ".flake8"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".sonarcloud.properties"
      - ".yamllint"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "ci"
      - "migrate-components.sh"
      - "nudge_migration"
      - "pyproject.toml"
      - "quay_xfer.sh"
      - "requirements.txt"
    role: architecture
  - id: internal-services
    url: https://github.com/konflux-ci/internal-services
    ref: main
    paths:
      - ".agents"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".pr_agent.toml"
      - ".sonarcloud.properties"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODE_OF_CONDUCT.md"
      - "CONTRIBUTING.md"
      - "DEMO.md"
      - "Dockerfile"
      - "LICENSE"
      - "LIVE_DEMO.MD"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "api"
      - "codecov.yml"
      - "config"
      - "controllers"
      - "coverage_init.go"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "integration-tests"
      - "loader"
      - "main.go"
      - "metadata"
      - "metrics"
      - "tekton"
    role: architecture
  - id: java-pipelines
    url: https://github.com/konflux-ci/java-pipelines
    ref: main
    paths:
      - ".cruft.json"
      - ".github"
      - ".gitignore"
      - ".tekton"
      - "AGENTS.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "SHARED-CI.md"
      - "external-task"
      - "hack"
      - "manifests"
      - "pipelines"
      - "policies"
      - "renovate.json"
      - "task"
    role: architecture
  - id: kargo
    url: https://github.com/konflux-ci/kargo
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitmodules"
      - ".tekton"
      - ".yamllint.yaml"
      - "AGENTS.md"
      - "CODEOWNERS"
      - "Containerfile"
      - "LICENSE"
      - "OWNERS"
      - "README.md"
      - "SECURITY.md"
      - "artifacts.lock.yaml"
      - "hack"
      - "hi.repo"
      - "kargo"
      - "renovate.json"
      - "rpms.in.yaml"
      - "rpms.lock.yaml"
    role: architecture
  - id: konflux-build-cli
    url: https://github.com/konflux-ci/konflux-build-cli
    ref: main
    paths:
      - ".claude"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci.yaml"
      - ".pr_agent.toml"
      - ".tekton"
      - "AGENTS.md"
      - "CHANGELOG.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "VERSION"
      - "cmd"
      - "codecov.yml"
      - "deps"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "integration_tests"
      - "main.go"
      - "pkg"
      - "renovate.json"
      - "testutil"
    role: architecture
  - id: konflux-ci
    url: https://github.com/konflux-ci/konflux-ci
    ref: main
    paths:
      - ".agents"
      - ".claude"
      - ".codecov.yml"
      - ".cursor"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".tekton"
      - "AGENTS.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "README.md"
      - "RELEASE.md"
      - "SECURITY.md"
      - "assets"
      - "dependencies"
      - "deploy-deps.sh"
      - "deploy-image-controller.sh"
      - "deploy-konflux-on-ocp.sh"
      - "deploy-test-resources.sh"
      - "generate-err-logs.sh"
      - "integrations"
      - "kind-config.yaml"
      - "operator"
      - "pipelines"
      - "renovate.json"
      - "scripts"
      - "skills"
      - "tasks"
      - "test"
      - "wait-for-all.sh"
    role: architecture
  - id: konflux-ci-github-io
    url: https://github.com/konflux-ci/konflux-ci.github.io
    ref: main
    paths:
      - ".codecov.yml"
      - ".devcontainer"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".mcp.json"
      - ".yarnrc.yml"
      - "CLAUDE.md"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "data"
      - "docusaurus.config.ts"
      - "env.example"
      - "eslint.config.mjs"
      - "package.json"
      - "scripts"
      - "sidebars.ts"
      - "src"
      - "static"
      - "tsconfig.json"
      - "yarn.lock"
    role: architecture
  - id: konflux-clamav
    url: https://github.com/konflux-ci/konflux-clamav
    ref: main
    paths:
      - ".agentready"
      - ".claude"
      - ".fullsend"
      - ".github"
      - ".gitlint"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "artifacts.lock.yaml"
      - "epel.repo"
      - "extract-archives.py"
      - "fetch-db-and-tools.sh"
      - "integration-tests"
      - "rpms.in.yaml"
      - "rpms.lock.yaml"
      - "skills"
      - "start-clamd.sh"
      - "test"
      - "ubi.repo"
      - "whitelist.ign2"
    role: architecture
  - id: konflux-devlake-dashboards
    url: https://github.com/konflux-ci/konflux-devlake-dashboards
    ref: main
    paths:
      - ".pr_agent.toml"
      - ".tekton"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "dashboards"
      - "docs"
      - "img"
      - "provisioning"
    role: architecture
  - id: konflux-devlake-mcp
    url: https://github.com/konflux-ci/konflux-devlake-mcp
    ref: main
    paths:
      - ".claude-plugin"
      - ".coveragerc"
      - ".cursorrules"
      - ".dockerignore"
      - ".flake8"
      - ".github"
      - ".gitignore"
      - ".pr_agent.toml"
      - ".pre-commit-config.yaml"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Containerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "__init__.py"
      - "codecov.yml"
      - "docker-compose.yml"
      - "docs"
      - "integration-tests"
      - "k8s"
      - "konflux-devlake-mcp.py"
      - "pyproject.toml"
      - "pytest.ini"
      - "requirements.txt"
      - "run_tests.py"
      - "scripts"
      - "server"
      - "skills"
      - "testdata"
      - "tests"
      - "tools"
      - "utils"
    role: architecture
  - id: konflux-lightspeed
    url: https://github.com/konflux-ci/konflux-lightspeed
    ref: main
    paths:
      - ".env.example"
      - ".github"
      - ".gitignore"
      - ".pr_agent.toml"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "README.md"
      - "SECURITY.md"
      - "deploy"
      - "docs"
      - "hack"
      - "local"
      - "scripts"
    role: architecture
  - id: konflux-operator-tasks
    url: https://github.com/konflux-ci/konflux-operator-tasks
    ref: main
    paths:
      - ".cruft.json"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".pr_agent.toml"
      - ".sonarcloud.properties"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "SHARED-CI.md"
      - "codecov.yml"
      - "hack"
      - "pipelines"
      - "policies"
      - "renovate.json"
      - "stepactions"
      - "task"
      - "task-generator"
    role: architecture
  - id: konflux-operator-trusted-sources
    url: https://github.com/konflux-ci/konflux-operator-trusted-sources
    ref: main
    paths:
      - ".cursor"
      - ".github"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "ci-policy.yaml"
      - "data"
      - "renovate.json"
    role: architecture
  - id: konflux-sast-tasks
    url: https://github.com/konflux-ci/konflux-sast-tasks
    ref: main
    paths:
      - ".cruft.json"
      - ".github"
      - ".gitignore"
      - ".sonarcloud.properties"
      - ".tekton"
      - ".yamllint"
      - "CODEOWNERS"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "SHARED-CI.md"
      - "archived-tasks"
      - "hack"
      - "policies"
      - "renovate.json"
      - "task"
      - "task-generator"
    role: architecture
  - id: konflux-test
    url: https://github.com/konflux-ci/konflux-test
    ref: main
    paths:
      - ".agentready"
      - ".claude"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".hadolint.yaml"
      - ".regal"
      - ".shellcheckrc"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "artifacts.lock.yaml"
      - "codecov.yml"
      - "epel-testing.repo"
      - "epel.repo"
      - "hack"
      - "integration-tests"
      - "parsers"
      - "policies"
      - "python"
      - "rpms.in.yaml"
      - "rpms.lock.yaml"
      - "skills"
      - "test"
      - "ubi.repo"
      - "unittests"
      - "unittests_bash"
      - "unittests_python"
    role: architecture
  - id: konflux-test-tasks
    url: https://github.com/konflux-ci/konflux-test-tasks
    ref: main
    paths:
      - ".agentready"
      - ".claude"
      - ".cruft.json"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".sonarcloud.properties"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "OWNERS"
      - "README.md"
      - "SECURITY.md"
      - "SHARED-CI.md"
      - "codecov.yml"
      - "hack"
      - "policies"
      - "renovate.json"
      - "skills"
      - "task"
      - "task-generator"
    role: architecture
  - id: konflux-ui
    url: https://github.com/konflux-ci/konflux-ui
    ref: main
    paths:
      - ".agents"
      - ".claude"
      - ".codecov.yml"
      - ".coderabbit.yaml"
      - ".cursor"
      - ".devcontainer"
      - ".dockerignore"
      - ".env"
      - ".eslintignore"
      - ".eslintrc.cjs"
      - ".eslintrc.restrict-imports.cjs"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".husky"
      - ".integration-tests"
      - ".mcp.json"
      - ".prettierignore"
      - ".prettierrc"
      - ".size-limit.json"
      - ".storybook"
      - ".stylelintrc.json"
      - ".swcrc"
      - ".tekton"
      - ".yarn"
      - ".yarnrc.yml"
      - "AGENTS.md"
      - "AI_authorized_emails.txt"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "Dockerfile.instrumented"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "aliases.config.js"
      - "commitlint.config.js"
      - "config"
      - "docs"
      - "e2e-tests"
      - "jest.config.js"
      - "package.json"
      - "pr_check.sh"
      - "public"
      - "renovate.json"
      - "scripts"
      - "setup.sh"
      - "src"
      - "tsconfig.json"
      - "tsconfig.storybook.json"
      - "webpack.config.js"
      - "webpack.dev.config.js"
      - "webpack.instrumented.config.js"
      - "webpack.prod.config.js"
      - "yarn.lock"
    role: architecture
  - id: kueue-external-admission
    url: https://github.com/konflux-ci/kueue-external-admission
    ref: main
    paths:
      - ".devcontainer"
      - ".dockerignore"
      - ".github"
      - ".gitignore"
      - ".golangci.yml"
      - ".tekton"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "admission-check.yaml"
      - "cmd"
      - "codecov.yml"
      - "config"
      - "configmap.yaml"
      - "deploy"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "internal"
      - "pkg"
      - "test"
    role: architecture
  - id: loadtest
    url: https://github.com/konflux-ci/loadtest
    ref: main
    paths:
      - ".agentready-config.yaml"
      - ".claude"
      - ".dockerignore"
      - ".github"
      - ".gitignore"
      - ".pre-commit-config.yaml"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CONTEXT.md"
      - "Containerfile"
      - "GEMINI.md"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.md"
      - "SECURITY.md"
      - "ci-scripts"
      - "cluster_read_config.yaml"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "loadtest.go"
      - "pkg"
      - "probetest.go"
      - "renovate.json"
      - "requirements.txt"
      - "skills-lock.json"
      - "watch-experiment.go"
    role: architecture
  - id: maven-lockfile
    url: https://github.com/konflux-ci/maven-lockfile
    ref: develop
    paths:
      - ".claude"
      - ".github"
      - ".gitignore"
      - ".mvn"
      - "CHANGELOG.md"
      - "CLAUDE.md"
      - "Contributing.md"
      - "License"
      - "README.md"
      - "action.yml"
      - "jreleaser.yml"
      - "lockfile.json"
      - "maven_plugin"
      - "pom.xml"
      - "qodana.yml"
      - "renovate.json"
      - "security.md"
      - "template"
    role: architecture
  - id: mintmaker
    url: https://github.com/konflux-ci/mintmaker
    ref: main
    paths:
      - ".adr-dir"
      - ".claude"
      - ".cursor"
      - ".dockerignore"
      - ".editorconfig"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci.yaml"
      - ".kube-linter.yaml"
      - ".markdownlint.json"
      - ".mockery.yaml"
      - ".pr_agent.toml"
      - ".pre-commit-config.yaml"
      - ".tekton"
      - "AGENTS.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "api"
      - "cmd"
      - "codecov.yml"
      - "config"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "internal"
      - "licenses"
      - "skills"
      - "test"
      - "tools"
    role: architecture
  - id: mintmaker-osv-database
    url: https://github.com/konflux-ci/mintmaker-osv-database
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".pr_agent.toml"
      - ".tekton"
      - "AGENTS.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "cleanup.py"
    role: architecture
  - id: mintmaker-presets
    url: https://github.com/konflux-ci/mintmaker-presets
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".pr_agent.toml"
      - "AGENTS.md"
      - "CODEOWNERS"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "cve-automerge-all.json"
      - "cve-automerge-critical.json"
      - "cve-automerge-high.json"
      - "cve-automerge-moderate.json"
      - "disable-minor-updates.json"
      - "group-python-poetry.json"
      - "group-python-requirements.json"
      - "refresh-rpm-lockfiles.json"
      - "update-fedora-to-stable.json"
    role: architecture
  - id: mintmaker-renovate-image
    url: https://github.com/konflux-ci/mintmaker-renovate-image
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".hadolint.yaml"
      - ".markdownlint.json"
      - ".pr_agent.toml"
      - ".tekton"
      - "AGENTS.md"
      - "CODEOWNERS"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "install-python.sh"
    role: architecture
  - id: mintmaker-schedule-calculator
    url: https://github.com/konflux-ci/mintmaker-schedule-calculator
    ref: main
    paths:
      - ".claude"
      - ".codecov.yml"
      - ".cursor"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".pr_agent.toml"
      - ".python-version"
      - ".tekton"
      - "AGENTS.md"
      - "CHANGELOG.md"
      - "CLAUDE.md"
      - "Containerfile"
      - "README.md"
      - "SECURITY.md"
      - "licenses"
      - "pyproject.toml"
      - "requirements-build.txt"
      - "requirements.txt"
      - "rpms.in.yaml"
      - "rpms.lock.yaml"
      - "skills"
      - "src"
      - "tests"
      - "ubi.repo"
      - "uv.lock"
    role: architecture
  - id: mobster
    url: https://github.com/konflux-ci/mobster
    ref: main
    paths:
      - ".claude"
      - ".codecov.yml"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".pre-commit-config.yaml"
      - ".release-please-manifest.json"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CHANGELOG.md"
      - "CONTRIBUTING.md"
      - "Containerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "best_practices.md"
      - "compose.yaml"
      - "docs"
      - "governance.md"
      - "hack"
      - "mkdocs.yml"
      - "poetry.lock"
      - "pyproject.toml"
      - "release-please-config.json"
      - "renovate.json"
      - "scripts"
      - "skills"
      - "src"
      - "tasks"
      - "tests"
      - "tox.ini"
    role: architecture
  - id: multi-arch
    url: https://github.com/konflux-ci/multi-arch
    ref: main
    paths:
      - "LICENSE"
      - "README.md"
    role: architecture
  - id: multi-platform-controller
    url: https://github.com/konflux-ci/multi-platform-controller
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci.yaml"
      - ".mise.toml"
      - ".pr_agent.toml"
      - ".sonarcloud.properties"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "Dockerfile.otp"
      - "GEMINI.md"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.adoc"
      - "SECURITY.md"
      - "cmd"
      - "codecov.yml"
      - "deploy"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "pkg"
      - "skills"
      - "test"
    role: architecture
  - id: namespace-lister
    url: https://github.com/konflux-ci/namespace-lister
    ref: main
    paths:
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci.yaml"
      - ".snyk"
      - ".tekton"
      - ".yamllint.yaml"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.md"
      - "SECURITY.md"
      - "acceptance"
      - "access_cache_startup.go"
      - "authenticator.go"
      - "authenticator_test.go"
      - "codecov.yml"
      - "config"
      - "coverage_init.go"
      - "env.go"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "http_api_handler_list.go"
      - "http_api_handler_list_test.go"
      - "http_api_server.go"
      - "interfaces_test.go"
      - "internal"
      - "main.go"
      - "metrics.go"
      - "metrics_test.go"
      - "mocks"
      - "namespace_lister.go"
      - "namespace_lister_suite_test.go"
      - "namespacelister_subject.go"
      - "namespacelister_subject_test.go"
      - "performance_test.go"
      - "pkg"
      - "rbac_authorizer.go"
      - "rbac_authorizer_test.go"
      - "renovate.json"
      - "skills"
    role: architecture
  - id: notification-service
    url: https://github.com/konflux-ci/notification-service
    ref: main
    paths:
      - ".claude"
      - ".codecov.yml"
      - ".cursor"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci-lint-version"
      - ".golangci.yml"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "cmd"
      - "config"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "internal"
      - "pkg"
      - "renovate.json"
      - "skills"
      - "test"
    role: architecture
  - id: oauth2-proxy
    url: https://github.com/konflux-ci/oauth2-proxy
    ref: main
    paths:
      - ".containerignore"
      - ".dockerignore"
      - ".github"
      - ".gitignore"
      - ".gitmodules"
      - ".pre-commit-config.yaml"
      - ".tekton"
      - ".yamllint.yaml"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "Containerfile"
      - "LICENSE"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.md"
      - "SECURITY.md"
      - "oauth2-proxy"
      - "renovate.json"
      - "skills"
    role: architecture
  - id: olm-operator-konflux-sample
    url: https://github.com/konflux-ci/olm-operator-konflux-sample
    ref: main
    paths:
      - ".github"
      - ".gitignore"
      - ".gitmodules"
      - ".hadolint.yaml"
      - ".shellcheckrc"
      - ".tekton"
      - ".yamllint"
      - "Containerfile.gatekeeper"
      - "Containerfile.gatekeeper-operator"
      - "Containerfile.gatekeeper-operator-bundle"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "bundle-hack"
      - "docs"
      - "drift-cache"
      - "drift-detection"
      - "gatekeeper"
      - "gatekeeper-operator"
      - "renovate.json"
      - "requirements.txt"
      - "tox.ini"
      - "v4.13"
      - "v4.22"
    role: architecture
  - id: operator-foundry
    url: https://github.com/konflux-ci/operator-foundry
    ref: main
    paths:
      - ".codecov.yml"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci.yml"
      - ".hadolint.yaml"
      - ".pr_agent.toml"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "cmd"
      - "go.mod"
      - "go.sum"
      - "internal"
      - "pkg"
      - "renovate.json"
    role: architecture
  - id: operator-toolkit
    url: https://github.com/konflux-ci/operator-toolkit
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".idea"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "codecov.yml"
      - "conditions"
      - "controller"
      - "go.mod"
      - "go.sum"
      - "loader"
      - "metadata"
      - "predicates"
      - "test"
      - "utils"
      - "webhook"
    role: architecture
  - id: perfscale
    url: https://github.com/konflux-ci/perfscale
    ref: main
    paths:
      - ".agentready-config.yaml"
      - ".claude"
      - ".github"
      - ".gitignore"
      - ".pre-commit-config.yaml"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "GEMINI.md"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "cleanup-dashboard.sh"
      - "docs"
      - "grafana"
      - "grafonnet-workdir"
      - "infra"
      - "renovate.json"
      - "ruff.toml"
      - "skills-lock.json"
      - "tools"
      - "update-infra-ref.sh"
    role: architecture
  - id: pipeline-migration-tool
    url: https://github.com/konflux-ci/pipeline-migration-tool
    ref: main
    paths:
      - ".claude"
      - ".github"
      - ".gitignore"
      - ".tekton"
      - "AGENTS.md"
      - "CODEOWNERS"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "VERSION"
      - "codecov.yml"
      - "hack"
      - "pyproject.toml"
      - "renovate.json"
      - "requirements-build.in"
      - "requirements-build.txt"
      - "requirements-test.txt"
      - "requirements.txt"
      - "rpms.in.yaml"
      - "rpms.lock.yaml"
      - "skills"
      - "src"
      - "tests"
      - "tox.ini"
    role: architecture
  - id: pipeline-samples
    url: https://github.com/konflux-ci/pipeline-samples
    ref: main
    paths:
      - "README.md"
      - "pipelines"
    role: architecture
  - id: pr-review-webhook
    url: https://github.com/konflux-ci/pr-review-webhook
    ref: main
    paths:
      - "LICENSE"
      - "openspec"
    role: architecture
  - id: project-controller
    url: https://github.com/konflux-ci/project-controller
    ref: main
    paths:
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci-lint-version"
      - ".golangci.yml"
      - ".mise.toml"
      - ".tekton"
      - ".vscode"
      - ".yamllint"
      - "AGENTS.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "api"
      - "cmd"
      - "codecov.yml"
      - "config"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "internal"
      - "pkg"
      - "renovate.json"
      - "skills"
      - "test"
    role: architecture
  - id: qe-tools
    url: https://github.com/konflux-ci/qe-tools
    ref: main
    paths:
      - ".claude"
      - ".cobra.yaml"
      - ".github"
      - ".gitignore"
      - ".golangci.yml"
      - ".pr_agent.toml"
      - ".pre-commit-config.yaml"
      - ".sonarcloud.properties"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "_config.yml"
      - "agentready-improvements.md"
      - "assets"
      - "cmd"
      - "codecov.yml"
      - "config"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "main.go"
      - "pkg"
      - "skills"
      - "test"
      - "tools"
    role: architecture
  - id: quality-dashboard
    url: https://github.com/konflux-ci/quality-dashboard
    ref: main
    paths:
      - ".github"
      - ".gitignore"
      - ".gitleaks.toml"
      - ".pr_agent.toml"
      - ".tekton"
      - "LICENSE"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "README.md"
      - "backend"
      - "dex"
      - "frontend"
      - "hack"
    role: architecture
  - id: refresh-rpm-lockfiles
    url: https://github.com/konflux-ci/refresh-rpm-lockfiles
    ref: main
    paths:
      - ".codecov.yml"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".pr_agent.toml"
      - ".pre-commit-config.yaml"
      - ".python-version"
      - "AGENTS.md"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "pyproject.toml"
      - "src"
      - "tests"
      - "uv.lock"
    role: architecture
  - id: release-service
    url: https://github.com/konflux-ci/release-service
    ref: main
    paths:
      - ".agents"
      - ".claude"
      - ".dockerignore"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".golangci.yml"
      - ".markdownlint.json"
      - ".pr_agent.toml"
      - ".pre-commit-config.yaml"
      - ".repomixignore"
      - ".sonarcloud.properties"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODE_OF_CONDUCT.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "PROJECT"
      - "README.md"
      - "SECURITY.md"
      - "api"
      - "cache"
      - "codecov.yml"
      - "config"
      - "controllers"
      - "coverage_init.go"
      - "docs"
      - "e2e-tests"
      - "git"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "integration-tests"
      - "kubearchive"
      - "loader"
      - "main.go"
      - "metadata"
      - "metrics"
      - "repomix.config.json"
      - "retry"
      - "syncer"
      - "tekton"
      - "tracing"
    role: architecture
  - id: release-service-automations
    url: https://github.com/konflux-ci/release-service-automations
    ref: main
    paths:
      - ".github"
      - "LICENSE"
      - "SECURITY.md"
      - "mintMaker"
      - "pr-ai-labeler"
      - "pr-assigner"
      - "pr-prod-approval-labeler"
      - "promote-controller"
      - "user-map.yaml"
    role: architecture
  - id: release-service-catalog
    url: https://github.com/konflux-ci/release-service-catalog
    ref: development
    paths:
      - ".agents"
      - ".claude"
      - ".cursor"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".pr_agent.toml"
      - ".pre-commit-config.yaml"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "CODE_OF_CONDUCT.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "best_practices.md"
      - "codecov.yml"
      - "docs"
      - "hub"
      - "integration-tests"
      - "pipelines"
      - "pull_request_template.md"
      - "scripts"
      - "stepactions"
      - "tasks"
    role: architecture
  - id: release-service-catalog-e2e-base
    url: https://github.com/konflux-ci/release-service-catalog-e2e-base
    ref: main
    paths:
      - "Dockerfile"
      - "SECURITY.md"
    role: architecture
  - id: release-service-collectors
    url: https://github.com/konflux-ci/release-service-collectors
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "codecov.yml"
      - "lib"
      - "requirements-dev.txt"
      - "requirements.txt"
      - "tests"
    role: architecture
  - id: release-service-docs
    url: https://github.com/konflux-ci/release-service-docs
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - "antora-lunr-ui"
      - "antora-playbook.yml"
      - "docs"
      - "package-lock.json"
      - "package.json"
    role: architecture
  - id: release-service-monitor
    url: https://github.com/konflux-ci/release-service-monitor
    ref: main
    paths:
      - ".agents"
      - ".claude"
      - ".dockerignore"
      - ".github"
      - ".gitignore"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "config"
      - "go.mod"
      - "go.sum"
      - "main.go"
      - "pkg"
      - "policy.json"
    role: architecture
  - id: release-service-utils
    url: https://github.com/konflux-ci/release-service-utils
    ref: main
    paths:
      - ".claude"
      - ".cursor"
      - ".flake8"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".python-version"
      - ".sonarcloud.properties"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "ci"
      - "codecov.yml"
      - "copy-application.sh"
      - "data"
      - "developer-portal-wrapper"
      - "docs"
      - "get-kubeconfig-from-service-account.sh"
      - "integration-tests"
      - "kafka"
      - "publish-to-cgw-wrapper"
      - "pubtools-marketplacesvm-wrapper"
      - "pubtools-pulp-wrapper"
      - "pyproject.toml"
      - "pyxis"
      - "schemas"
      - "scripts"
      - "setup-quay-push-secret.sh"
      - "skills"
      - "src"
      - "templates"
      - "utils"
      - "uv.lock"
    role: architecture
  - id: reverse-proxy
    url: https://github.com/konflux-ci/reverse-proxy
    ref: main
    paths:
      - ".claude"
      - ".codecov.yml"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci-lint-version"
      - ".golangci.yml"
      - ".govulncheck-version"
      - ".tekton"
      - "AGENTS.md"
      - "Containerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "certwatcher"
      - "cmd"
      - "filewatcher"
      - "go.mod"
      - "go.sum"
      - "impersonate"
      - "renovate.json"
      - "scripts"
      - "skills"
    role: architecture
  - id: rpm-lockfile-prototype
    url: https://github.com/konflux-ci/rpm-lockfile-prototype
    ref: main
    paths:
      - ".agents"
      - ".flake8"
      - ".github"
      - ".gitignore"
      - ".packit.yaml"
      - "CHANGELOG.md"
      - "COPYING"
      - "Containerfile"
      - "README.md"
      - "SECURITY.md"
      - "codecov.yml"
      - "pyproject.toml"
      - "python-rpm-lockfile-prototype.spec"
      - "rpm_lockfile"
      - "tests"
    role: architecture
  - id: rpmbuild-pipeline
    url: https://github.com/konflux-ci/rpmbuild-pipeline
    ref: main
    paths:
      - ".claude"
      - ".gemini"
      - ".github"
      - ".gitignore"
      - ".pre-commit-config.yaml"
      - ".tekton"
      - ".tektonlintrc.yaml"
      - ".yamllint.conf"
      - "AGENTS.md"
      - "CONTRIBUTING.md"
      - "COPYING"
      - "README.md"
      - "SECURITY.md"
      - "diff-flavor.sh"
      - "docs"
      - "other-flavors.sh"
      - "pipeline"
      - "renovate.json"
      - "task"
      - "test-konflux-build-locally"
    role: architecture
  - id: rpmbuild-pipeline-environment-container
    url: https://github.com/konflux-ci/rpmbuild-pipeline-environment-container
    ref: main
    paths:
      - ".codecov.yml"
      - ".gemini"
      - ".github"
      - ".gitignore"
      - ".pre-commit-config.yaml"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CONTRIBUTING.md"
      - "COPYING"
      - "Containerfile"
      - "Containerfile.dev"
      - "README.md"
      - "SECURITY.md"
      - "adr"
      - "arch-specific-macro-overrides.json"
      - "patch-git-prepare.sh"
      - "pylintrc"
      - "python_scripts"
      - "renovate.json"
      - "repofiles"
      - "resolv.conf"
      - "rpmautospec-norpm.patch"
      - "run_tests.sh"
      - "site-defaults.cfg"
      - "test_requirements.txt"
      - "tests"
    role: architecture
  - id: rpmbuild-pipeline-monorepo-mock-config-test
    url: https://github.com/konflux-ci/rpmbuild-pipeline-monorepo-mock-config-test
    ref: main
    paths:
      - ".gitignore"
      - "mock"
      - "rpms"
    role: architecture
  - id: rpmbuild-pipeline-test-sources
    url: https://github.com/konflux-ci/rpmbuild-pipeline-test-sources
    ref: main
    paths:
      - "LICENSE"
      - "NOTICE"
      - "README.md"
      - "broken-noarch-subpackage"
      - "gather-rpms.tar.gz"
      - "git-repos"
      - "pytest-rpms"
      - "valid-noarch-subpackage"
    role: architecture
  - id: sample-component-golang
    url: https://github.com/konflux-ci/sample-component-golang
    ref: main
    paths:
      - ".fullsend"
      - ".gitignore"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "demo"
      - "go.mod"
      - "go.sum"
      - "main.go"
      - "pipelines"
      - "renovate.json"
      - "skills"
    role: architecture
  - id: sample-component-golang-updater
    url: https://github.com/konflux-ci/sample-component-golang-updater
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "demo"
      - "go.mod"
      - "go.sum"
      - "main.go"
      - "renovate.json"
      - "skills"
    role: architecture
  - id: segment-bridge
    url: https://github.com/konflux-ci/segment-bridge
    ref: main
    paths:
      - ".claude"
      - ".containerignore"
      - ".cursor"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitlint"
      - ".golangci.yml"
      - ".markdownlint.json"
      - ".markdownlintignore"
      - ".pr_agent.toml"
      - ".pre-commit-config.yaml"
      - ".repomixignore"
      - ".snyk"
      - ".tekton"
      - ".vscode"
      - ".yamllint.yaml"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "README.md"
      - "SECURITY.md"
      - "artifacts.lock.yaml"
      - "codecov.yml"
      - "config"
      - "containerfixture"
      - "data"
      - "docs"
      - "fetch-application-records"
      - "fetch-component-records"
      - "fetch-konflux-op-records"
      - "fetch-namespace-records"
      - "fetch-release-records"
      - "fetch-sumo-cli-login-counts"
      - "fetch-tekton-records"
      - "get-konflux-public-info"
      - "go.mod"
      - "go.sum"
      - "kwok"
      - "mise.toml"
      - "renovate.json"
      - "repomix.config.json"
      - "requirements.lock"
      - "requirements.txt"
      - "schema"
      - "scripts"
      - "segment"
      - "skills"
      - "stats"
      - "tekton-e2e"
      - "tekton-main-job"
      - "tekton-to-segment"
      - "testfixture"
      - "webfixture"
    role: architecture
  - id: smee-sidecar
    url: https://github.com/konflux-ci/smee-sidecar
    ref: main
    paths:
      - ".claude"
      - ".cursor"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".golangci-lint-version"
      - ".golangci.yml"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "cmd"
      - "codecov.yml"
      - "go.mod"
      - "go.sum"
      - "renovate.json"
      - "skills"
      - "test"
    role: architecture
  - id: sprayproxy
    url: https://github.com/konflux-ci/sprayproxy
    ref: main
    paths:
      - ".dockerignore"
      - ".gitignore"
      - ".pr_agent.toml"
      - ".tekton"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "cmd"
      - "config"
      - "coverage.out"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "main.go"
      - "pkg"
      - "test"
      - "vendor"
    role: architecture
  - id: support
    url: https://github.com/konflux-ci/support
    ref: main
    paths:
      - ".github"
      - "LICENSE"
      - "README.MD"
    role: architecture
  - id: task-repo-shared-ci
    url: https://github.com/konflux-ci/task-repo-shared-ci
    ref: main
    paths:
      - ".github"
      - ".gitignore"
      - ".yamllint.yaml"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "SHARED-CI.md"
      - "cookiecutter.json"
      - "docs"
      - "hack"
      - "renovate.json"
      - "requirements-test.in"
      - "requirements-test.txt"
      - "ta-generator"
      - "task"
      - "tests"
    role: architecture
  - id: task-runner
    url: https://github.com/konflux-ci/task-runner
    ref: main
    paths:
      - ".claude"
      - ".containerignore"
      - ".github"
      - ".gitignore"
      - ".gitmodules"
      - ".tekton"
      - "AGENTS.md"
      - "CHANGELOG.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "Containerfile"
      - "Installed-Software.md"
      - "LICENSE"
      - "Makefile"
      - "README.md"
      - "SECURITY.md"
      - "VERSION"
      - "deps"
      - "devtool"
      - "docs"
      - "local-tools"
      - "pyproject.toml"
      - "renovate.json5"
      - "tests"
      - "uv.lock"
    role: architecture
  - id: tekton-integration-catalog
    url: https://github.com/konflux-ci/tekton-integration-catalog
    ref: main
    paths:
      - ".claude"
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".gitleaks.toml"
      - ".hadolint.yaml"
      - ".pr_agent.toml"
      - ".shellcheckrc"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CODEOWNERS"
      - "CONTRIBUTING.md"
      - "LICENSE.txt"
      - "README.md"
      - "SECURITY.md"
      - "agentready-improvements.md"
      - "checkton-local.sh"
      - "docs"
      - "konflux"
      - "pipelineruns"
      - "pipelines"
      - "renovate.json"
      - "scripts"
      - "skills"
      - "stepactions"
      - "tasks"
      - "tests"
    role: architecture
  - id: tekton-kueue
    url: https://github.com/tektoncd/tekton-kueue
    ref: main
    paths:
      - ".devcontainer"
      - ".dockerignore"
      - ".github"
      - ".gitignore"
      - ".golangci.yml"
      - ".ko.yaml"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "CONTRIBUTING.md"
      - "DEVELOPMENT.md"
      - "Dockerfile"
      - "LICENSE"
      - "Makefile"
      - "OWNERS"
      - "OWNERS_ALIASES"
      - "PROJECT"
      - "README.md"
      - "best_practices.md"
      - "cmd"
      - "code-of-conduct.md"
      - "codecov.yml"
      - "config"
      - "docs"
      - "go.mod"
      - "go.sum"
      - "hack"
      - "internal"
      - "pkg"
      - "releases.md"
      - "skills"
      - "tekton"
      - "test"
    role: architecture
  - id: tekton-tools
    url: https://github.com/konflux-ci/tekton-tools
    ref: main
    paths:
      - ".claude"
      - ".cursor"
      - ".fullsend"
      - ".github"
      - ".gitlint"
      - ".kube-linter.yaml"
      - ".tekton"
      - ".yamllint"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "OWNERS"
      - "Pipfile"
      - "Pipfile.lock"
      - "README.md"
      - "SECURITY.md"
      - "renovate.json"
      - "repos.d"
      - "skills"
      - "tasks"
    role: architecture
  - id: test-data-sast
    url: https://github.com/konflux-ci/test-data-sast
    ref: main
    paths:
      - "LICENSE"
      - "NOTICE"
      - "README.md"
      - "SECURITY.md"
      - "gcc"
      - "python-samples"
      - "test-project"
    role: architecture
  - id: testrepo
    url: https://github.com/konflux-ci/testrepo
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "entrypoint.sh"
      - "integration-tests"
      - "pipelines"
      - "skills"
    role: architecture
  - id: testrepo-updater
    url: https://github.com/konflux-ci/testrepo-updater
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".tekton"
      - "AGENTS.md"
      - "CLAUDE.md"
      - "Dockerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "entrypoint.sh"
      - "integration-tests"
      - "pipelines"
      - "skills"
    role: architecture
  - id: tools
    url: https://github.com/konflux-ci/tools
    ref: main
    paths:
      - ".fullsend"
      - ".github"
      - ".gitignore"
      - ".pipenv-version"
      - ".python-version"
      - ".tekton"
      - ".vscode"
      - "AGENTS.md"
      - "CONTRIBUTING.md"
      - "Dockerfile"
      - "LICENSE"
      - "Pipfile"
      - "Pipfile.lock"
      - "README.md"
      - "SECURITY.md"
      - "cmd"
      - "codecov.yml"
      - "data"
      - "format.sh"
      - "go.mod"
      - "go.sum"
      - "internal"
      - "pyproject.toml"
      - "renovate.json"
      - "skills"
      - "tests"
      - "verify_rpms"
    role: architecture
  - id: zot
    url: https://github.com/konflux-ci/zot
    ref: main
    paths:
      - ".gitmodules"
      - ".tekton"
      - "Containerfile"
      - "LICENSE"
      - "README.md"
      - "SECURITY.md"
      - "renovate.json"
      - "zot"
    role: architecture

  # Ownership breadth: teams and one-line clarifications for every
  # repository, from the Konflux team's own skill.
  - id: ownership
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - skills/red-hat-konflux-teams/
    role: architecture
  - id: mapping
    url: https://github.com/konflux-ci/agent-plugins
    ref: main
    paths:
      - skills/red-hat-konflux-teams/references/component-repositories.yaml
    role: mapping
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

# The konflux configuration group — all-repositories flavor

One group, 105 whole-repository sources plus the ownership data.
Where the sibling `konflux-group` skill reads curated architecture
repositories, this flavor makes the repositories themselves the
architecture context: each target repository is fetched in full, fresh
every run, so evidence is ground truth from the code — enough to ground
not just *which* repository owns the work but *how* the work would be
implemented there. Both the resolver and the decomposer read this skill.

**Search all of them, every time.** When resolving a repository,
validating whether a component is in the platform, or scoping an epic,
do not settle for a hint or a one-line summary: consult the repository
sources directly, and when unsure, search across all of them. Hints and
clarifications are starting points; the code, written by the code
owners, is the evidence. Nothing is pre-digested — the agent must go
and look, every run.

**What "in platform" means here:** a component is in the platform if
its repository is on the approved inventory list — the authoritative
boundary, not the source set. Sources declare each repository's
top-level entries (the loader cannot declare "the whole repository"
with one path); a repository that reorganizes gains its new top-level
entries on the next declaration update.

Two top-level directories cannot be declared — the path schema does
not accept them (`@types`, `{{cookiecutter.repo_root}}`); those
repositories are fetched without them, and this is one more reason the
clean fix is a loader-level whole-repo declaration.

Three repositories are declared at their new homes after renames
(`build-pipeline-tasks` → konflux-ci/container-build-catalog,
`tekton-kueue` → tektoncd/tekton-kueue, `coverport` →
fullsend-ai/coverport). Three are private and cannot be
credential-free sources (`external-secrets-operator`, `kyverno`,
`refinement`) — assignments for them must cite the ownership data.
`multi-arch-konflux-sample` no longer exists and is absent.

**Where the snapshots live:** the loader fetches every declared source
into `tmp/repo-resolution/sources/<id>/`, and `.context/architecture-context`
points at the *first* architecture source only. Read the rest from
`tmp/repo-resolution/sources/` — the full set is there, every run.

## The ownership source

`konflux-ci/agent-plugins` carries, in
`skills/red-hat-konflux-teams/`, every repository's owning team and a
one-line clarification, plus the generated references (component map,
repository inventory, component-to-repository hints). Use it for teams
and one-liners; use the repositories for everything deeper.

## Repository keys

Repository keys are bare repository names. The component map records
each as a single-element lineage in the `konflux-ci` organization;
`tekton-kueue` and `coverport` have since moved, and their map entries
resolve by redirect.

## The mapping source

`component-repositories.yaml` maps a Jira component to candidate
repository keys. Hints only: the resolver's second phase confirms or
overrides every entry against the repository sources.

## The tracker

KONFLUX has no URL-type field, so this group declares none: no `jira`
section. Until a publication decision is made, a repository-mode run of
this group stops at submission with an explicit error rather than
writing a wrong-shaped field.
