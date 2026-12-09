from .scheduling import Program, integer, labels


def apply(command, payload, records, policy, context):
    entry = next((record for record in records if record["id"] == payload.get("id")), None)
    if entry is None or entry.get("receipt") != payload.get("receipt"):
        raise ValueError("节目与许可凭证不匹配")
    current = entry.get("version", 1)
    if type(payload.get("version")) is not int or current != payload["version"]:
        raise ValueError("授权版本已变更")
    note = payload.get("note")
    if not isinstance(note, str) or not 4 <= len(note.strip()) <= 180:
        raise ValueError("提供授权变更理由")
    new = {**entry, "version": current + 1, "note": note.strip()}
    if command in ("pause_playout", "clear_playout"):
        state = "paused" if command == "pause_playout" else "cleared"
        if state == entry.get("status"):
            raise ValueError("节目已处于同一状态")
        if state == "cleared" and integer(payload.get("checked_minute"), "复核分钟", 0, 10080) >= entry["expires"]:
            raise ValueError("到期许可不能恢复")
        new["status"] = state
    elif command == "revise_window":
        receipt = payload.get("new_receipt")
        if not isinstance(receipt, str) or not receipt.startswith("LIC-") or receipt == entry["receipt"]:
            raise ValueError("新区间需独立许可凭证")
        new.update({"starts": payload.get("starts"), "expires": payload.get("expires"),
                    "receipt": receipt, "supersedes": entry["receipt"]})
    else:
        raise ValueError("不支持的播放许可操作")
    validated = Program.parse(new, labels(new["topics"]))
    if validated.expires - validated.starts < validated.length:
        raise ValueError("更正许可区间短于单期节目")
    return {"changes": [new], "response": {"id": entry["id"], "status": new["status"], "version": new["version"],
            "receipt": new["receipt"], "window": [new["starts"], new["expires"]]}}
