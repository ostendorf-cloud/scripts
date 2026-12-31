# Concept of scripts

## Purpose

Repositories that copy the same check can miss a fix made in another copy. A version of `oc-checks` gives the commit hook, local tasks and CI the same rules.

## Users

Contributors check a message before Git records it. Maintainers pin a release and review each update with its checksums.

## What it does

The command reads the caller's Git checkout and its optional `checks.toml`. It selects CI jobs by matching changed paths against the repository’s maps. It checks commit messages and sign-offs, GitHub signature verdicts, license headers, spelling, wording and Lighthouse scores for local pages. For local images it starts a container or Compose project, waits for readiness, runs an optional verification and removes the resources even after a failure. It can also install a chart in a private k3s cluster and prepare a pinned Helm test plugin. Only the header fixer changes source files. Lighthouse saves reports outside the checkout.

## What it does not do

The command does not install hooks, sign commits or publish releases for a project. The caller chooses and builds the images, defines service order and supplies the probes because readiness and job exit codes depend on the application. For Lighthouse the caller starts and stops sites and provides isolated test data because each project controls its own fixtures and sign-in. The caller owns chart assertions and deployment. Dictionary matches cannot judge a word in context. License checks recognize the opening lines and selected clauses. They cannot detect every edit to a license.

## Basics

A Python wheel supplies the code and version metadata for one executable archive. The command needs Python and Git. The optional Lighthouse command also uses the caller’s Node, Lighthouse and Chromium. Each page runs in a fresh browser profile for phone and desktop. Image runs need Docker or Podman and local images. A project with several services also needs a compatible Compose provider. Image checks can run offline when the fixtures can. Chart checks need a privileged container engine. The first plugin installation needs network access. GitHub verifies the commits of a pull request.
