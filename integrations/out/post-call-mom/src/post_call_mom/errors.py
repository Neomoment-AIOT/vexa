class PostCallError(Exception):
    pass


class NoAudioError(PostCallError):
    pass


class RouterError(PostCallError):
    pass


class ConfigError(PostCallError):
    pass
