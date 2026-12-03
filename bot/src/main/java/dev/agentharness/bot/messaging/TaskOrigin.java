package dev.agentharness.bot.messaging;

import com.fasterxml.jackson.annotation.JsonValue;

public enum TaskOrigin {
    TELEGRAM("telegram"),
    WEB("web");

    private final String value;

    TaskOrigin(String value) {
        this.value = value;
    }

    @JsonValue
    public String value() {
        return value;
    }
}
