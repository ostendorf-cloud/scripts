# Concept of scripts

## Purpose

Repositories that copy the same check can miss a fix made in another copy. A version of `oc-checks` gives the commit hook, local tasks and CI the same rules.

## Users

Contributors check a message before Git records it. Maintainers pin a release and review each update with its checksums.

## What it does

The command reads the caller's Git checkout and its optional `checks.toml`. It checks commit messages and sign-offs, GitHub signature verdicts, license headers, spelling and wording. Only the header fixer changes source files.

## What it does not do

The command does not select CI jobs, install hooks, sign commits or publish releases for a project. Dictionary matches cannot judge a word in context. License checks recognize the opening lines and selected clauses. They cannot detect every edit to a license.

## Basics

A Python wheel supplies the code and version metadata for one executable archive. The command needs Python and Git. Local checks need no network after installation. GitHub verifies the commits of a pull request.
