def admit_consumer(header, state):
    if header.get("route_epoch") != state.current_epoch:
        return "resync"
    return "admit"
