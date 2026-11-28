from secrets import SystemRandom


class NoValidDraw(ValueError):
    pass


def match_members(member_ids, forbidden, previous=None, rng=None):
    """Find an exact one-to-one matching without relaxing any exclusions."""
    members = list(member_ids)
    if len(members) < 2:
        raise NoValidDraw("At least two participating family members are needed.")
    rng = rng or SystemRandom()
    previous = previous or {}
    candidates = {}
    for giver in members:
        options = [
            recipient for recipient in members
            if recipient != giver and (giver, recipient) not in forbidden
        ]
        rng.shuffle(options)
        if previous.get(giver) in options:
            options.remove(previous[giver])
            options.insert(0, previous[giver])
        candidates[giver] = options
    rng.shuffle(members)
    members.sort(key=lambda member: len(candidates[member]))
    owners = {}

    for giver in members:
        # Iterative augmenting paths avoid recursion limits for larger families.
        queue = [giver]
        visited_givers = {giver}
        visited_recipients = set()
        parents = {}
        free_recipient = None
        for current in queue:
            for recipient in candidates[current]:
                if recipient in visited_recipients:
                    continue
                visited_recipients.add(recipient)
                parents[recipient] = current
                if recipient not in owners:
                    free_recipient = recipient
                    break
                owner = owners[recipient]
                if owner not in visited_givers:
                    visited_givers.add(owner)
                    queue.append(owner)
            if free_recipient is not None:
                break
        if free_recipient is None:
            raise NoValidDraw(
                "No complete draw satisfies the rules and repeat-history window. "
                "Add participants, remove an exclusion, or explicitly reduce the "
                "repeat-history window, then redraw."
            )
        recipient = free_recipient
        while True:
            current = parents[recipient]
            old_recipient = next(
                (target for target, owner in owners.items() if owner == current), None
            )
            owners[recipient] = current
            if old_recipient is None:
                break
            recipient = old_recipient

    return {giver: recipient for recipient, giver in owners.items()}
