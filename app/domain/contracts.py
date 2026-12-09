PROFILE = {"title": "河频地方台·重播授权节目编排", "direction": "时效精排与频道系列多样性",
    "summary": "河频地方台把本周可重播节目填进公共频道的短时段。旧的首选榜常把同系列的两集排在一起，或漏过将过期的场记授权。编导用节目篇长、地区授权和时效约束签出可交接的重播次序。",
    "object": "持有限时播放许可的地方广播节目和候补重播段",
    "outcome": "已避开同系列过度曝光并满足授权时长的重播编排清单",
    "workflow": ["登记本周节目和地域播放许可。", "选定接棒分钟和可用节目总时长。", "核对紧迫授权候选。",
                 "让节目系列在短时段内轮换。", "碰到素材下线时立即续排。", "将结果交给公共频道值班台。"]}
RECORDS = [
    {"id": "RF-TIDE", "series": "coastline", "topics": ["harbor", "weather"], "regions": ["lowbank"],
     "starts": 0, "expires": 142, "minutes": 9, "value": 16, "status": "cleared", "receipt": "LIC-780"},
    {"id": "RF-CANAL", "series": "coastline", "topics": ["harbor", "traffic"], "regions": ["lowbank"],
     "starts": 0, "expires": 175, "minutes": 7, "value": 17, "status": "cleared", "receipt": "LIC-782"},
    {"id": "RF-NIGHT", "series": "talks", "topics": ["harbor", "local"], "regions": ["lowbank"],
     "starts": 0, "expires": 360, "minutes": 8, "value": 12, "status": "cleared", "receipt": "LIC-790"},
    {"id": "RF-TRAIN", "series": "field-reports", "topics": ["local", "traffic"], "regions": ["lowbank", "hill"],
     "starts": 0, "expires": 230, "minutes": 5, "value": 7, "status": "cleared", "receipt": "LIC-813"},
    {"id": "RF-GUEST", "series": "talks", "topics": ["harbor"], "regions": ["hill"],
     "starts": 50, "expires": 310, "minutes": 6, "value": 15, "status": "cleared", "receipt": "LIC-822"},
]
POLICY = {"edition": 1, "max_per_series": 1, "urgent_within": 45, "urgent_gain": 8, "max_pool": 14, "topic_gain": 6}
OTHER_POLICY = {**POLICY, "edition": 2, "urgent_gain": 10}
QUERY = {"region": "lowbank", "topics": ["harbor"], "air_minute": 110, "minutes": 18}
DEMOS = [(QUERY, "RF-TIDE"), ({**QUERY, "region": "hill", "minutes": 6}, "RF-GUEST"),
         ({**QUERY, "air_minute": 144}, "RF-CANAL"), ({**QUERY, "region": "outbound"}, None)]
COMMANDS = {"pause_playout": "把指定许可暂时移出轮换。", "clear_playout": "复核许可后恢复同一节目。",
            "revise_window": "更新签收编号和授权时间范围。"}
