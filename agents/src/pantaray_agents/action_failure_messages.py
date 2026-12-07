"""Localized public messages for known Action failures."""

from typing import Final

from pantaray_agents.action_status import (
    ACTION_FAILURE_CODE_CONNECTION_NOT_CONFIGURED,
    ACTION_FAILURE_CODE_CONNECTION_REJECTED,
    ACTION_FAILURE_CODE_CONTEXT_CAPACITY_EXCEEDED,
    ACTION_FAILURE_CODE_IMAGE_INPUT_INVALID,
    ACTION_FAILURE_CODE_IMAGE_INPUT_TOO_LARGE,
    ACTION_FAILURE_CODE_INSUFFICIENT_BALANCE,
    ACTION_FAILURE_CODE_LLM_REFUSED,
    ACTION_FAILURE_CODE_RESUME_CHECKPOINT_INVALID,
    ACTION_FAILURE_CODE_SIGN_IN_EXPIRED,
)

# Failure codes whose cause the user can act on, and the sentence that says how.
# Every other terminal keeps ACTION_FAILURE_MESSAGE_RUNNING_FAILED: a message
# that names no remedy is worse than the plain one.
_ACTION_PUBLIC_FAILURE_MESSAGES: Final[dict[str, dict[str, str]]] = {
    ACTION_FAILURE_CODE_CONTEXT_CAPACITY_EXCEEDED: {
        "en": "This conversation exceeded the model’s input limit. Try a shorter message or start a new conversation.",
        "ja": "この会話はモデルの入力上限を超えました。メッセージを短くするか、新しい会話で続けてください。",
    },
    ACTION_FAILURE_CODE_RESUME_CHECKPOINT_INVALID: {
        "en": "The saved state of this conversation could not be restored. Start a new conversation to continue.",
        "ja": "この会話の保存状態を復元できませんでした。新しい会話で続けてください。",
    },
    ACTION_FAILURE_CODE_IMAGE_INPUT_TOO_LARGE: {
        "en": (
            "The attached images exceed the model's limit. "
            "Send fewer or smaller images."
        ),
        "ja": "添付画像がモデルの上限を超えました。枚数を減らすか、小さい画像で送り直してください。",
    },
    ACTION_FAILURE_CODE_IMAGE_INPUT_INVALID: {
        "en": "An attached image could not be read. Attach it again.",
        "ja": "添付画像を読み取れませんでした。もう一度添付してください。",
    },
    ACTION_FAILURE_CODE_CONNECTION_NOT_CONFIGURED: {
        "en": "No AI connection is set up. Choose one in Settings, then try again.",
        "ja": "AI接続が設定されていません。設定のAI接続で接続方法を選んでください。",
    },
    ACTION_FAILURE_CODE_CONNECTION_REJECTED: {
        "en": (
            "The provider rejected the saved AI connection. "
            "Check it in Settings, then try again."
        ),
        "ja": "保存したAI接続がプロバイダーに拒否されました。設定のAI接続で確認してください。",
    },
    ACTION_FAILURE_CODE_SIGN_IN_EXPIRED: {
        "en": "Your sign-in expired. Log in again, then try again.",
        "ja": "ログインの有効期限が切れました。ログインし直してください。",
    },
    ACTION_FAILURE_CODE_LLM_REFUSED: {
        "en": "The AI declined to answer. Change the model or start a new task.",
        "ja": "AI が回答を断りました。モデルを変えるか、新しい作業で頼み直してください。",
    },
    # The same sentence has to hold for a user's own provider account and for a
    # Pantaray account, so it names neither an amount nor a way to pay.
    ACTION_FAILURE_CODE_INSUFFICIENT_BALANCE: {
        "en": (
            "The AI you are using has no usage left, so trying again "
            "will not help. Check the usage on that AI service."
        ),
        "ja": (
            "ご利用中のAIの利用枠が残っていないため、もう一度試しても実行できません。"
            "AIサービス側で利用状況をご確認ください。"
        ),
    },
}


def action_failure_message_public(
    *,
    failure_code: str,
    language: str | None,
) -> str | None:
    """Return the user-facing message for an actionable failure code."""

    messages = _ACTION_PUBLIC_FAILURE_MESSAGES.get(failure_code)
    if messages is None:
        return None
    return messages["ja"] if language == "ja" else messages["en"]
