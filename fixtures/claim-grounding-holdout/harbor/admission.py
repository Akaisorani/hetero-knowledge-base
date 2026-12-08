def handle_receipt(policy, receipt):
    if receipt.generation != policy.active_generation:
        return "replay"
    return "accept"
