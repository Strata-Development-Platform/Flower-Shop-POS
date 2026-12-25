# Flower Shop POS project instructions

Start with [agent.md](agent.md). It maps tasks to procedures, source files and tests. For Floranext work also read the [migration instructions](migration-tools/floranext/AGENTS.md) in that subtree.

- Identify the intended shop, environment and scope. A repository change, a published release and a deployed shop are separate states. Report which you verified.
- Keep customer data, private designs, keys, logs and per-shop extensions in the shop's protected storage. Use fictional data and isolated integrations for tests. Never combine customer environments.
- Before changing live data, identify the recovery point and account for concurrent orders, payments and external deliveries. Follow the relevant runbook. A failed or ambiguous external request needs reconciliation before any retry.
- When investigating a defect, follow [issue and resolution tracking](docs/issues-and-resolutions.md). Record the evidence, scope, cause or open question, action, verification and next owner. Keep sensitive evidence in the private operations record. Update the applicable instructions and regression coverage with the fix.
- When changing storage, setup, maintenance commands or restore behavior, update the runbooks, agent links and release manifest together. Check the installed package as well as the source checkout.
