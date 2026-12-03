package dev.agentharness.bot.messaging;

import com.fasterxml.jackson.annotation.JsonValue;

/** Reply kinds from the contract (reply.schema.json). */
public enum ReplyType {
    ANSWER("answer"),
    USER_MESSAGE("user_message"),
    REMINDER("reminder"),
    ERROR("error");

    private final String value;

    ReplyType(String value) {
        this.value = value;
    }

    @JsonValue
    public String value() {
        return value;
    }
}
