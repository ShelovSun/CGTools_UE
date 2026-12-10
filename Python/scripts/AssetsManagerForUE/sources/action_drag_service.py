"""Forward the release snapshot to UE's native Content Browser FBX drop handler."""


def drop_action_files(payload, engine):
    bridge = getattr(engine, 'CGToolsAssetBridgeLibrary', None)
    drop = getattr(bridge, 'drop_fbx_files_at_screen_position', None)
    if drop is None:
        return False, u'动作拖入需要更新 CGToolsAssetBridge 配套插件并重启 UE'
    try:
        result = drop(list(payload['paths']), int(payload['screen_x']), int(payload['screen_y']))
        if isinstance(result, str):
            return not result, result
        return False, u'原生接口未确认拖入，请检查配套插件版本'
    except Exception as exc:
        return False, u'动作拖入失败：{0}'.format(exc)
