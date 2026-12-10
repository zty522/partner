# Guide

## Interface principle

Every capability interface must expose a structural protocol and a provider map.
Consumers depend on the protocol, never on a concrete adapter.

## Audit

The pattern should record read receipts and bounded character budgets so the
self-evolution loop can later prove what it learned.
