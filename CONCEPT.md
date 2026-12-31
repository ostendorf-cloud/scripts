# Concept of scripts

## Purpose

Repositories that copy the same check can miss a fix made in another copy. A version of `oc-checks` gives the commit hook, local tasks and CI the same rules.

## Users

Contributors check a message before Git records it. Maintainers pin a release and review each update with its checksums.

## What it does

The command reads the caller's Git checkout and its optional `checks.toml`. It selects CI jobs by matching changed paths against the repository’s maps. It checks commit messages and sign-offs, GitHub signature verdicts, license headers, spelling, wording and Lighthouse scores for local pages. Only the header fixer changes source files. Lighthouse saves reports outside the checkout.

## What it does not do

The command does not install hooks, sign commits or publish releases for a project. The caller starts and stops sites and provides isolated test data because each project controls its own fixtures and sign-in. Dictionary matches cannot judge a word in context. License checks recognize the opening lines and selected clauses. They cannot detect every edit to a license.

## Basics

A Python wheel supplies the code and version metadata for one executable archive. The command needs Python and Git. The optional Lighthouse command also uses the caller’s Node, Lighthouse and Chromium. Each page runs in a fresh browser profile for phone and desktop. Local checks need no network after installation. GitHub verifies the commits of a pull request.
