from autonomy.monitor import scan_inventory


def test_live_inventory_monitor():

    result = scan_inventory(
        company="Masterprojekt",
        item_codes=[
            "RM-001",
            "RM-002",
            "RM-004",
        ],
    )

    print(f"\nChecked at: {result.checked_at}")
    print(f"Detected findings: {len(result.findings)}")

    for finding in result.findings:

        print(f"\nItem: {finding.item_code}")
        print(f"Goal key: {finding.goal_key}")
        print(f"Finding: {finding.kind}")
        print(f"Actual stock: {finding.actual_qty}")
        print(f"Ordered quantity: {finding.ordered_qty}")
        print(f"Inventory position: {finding.inventory_position}")
        print(f"Reorder point: {finding.reorder_point}")
        print(f"Reason: {finding.reason}")

    for item_code, error in result.errors.items():

        print(f"\nError for {item_code}: {error}")

    assert result.successful, result.errors