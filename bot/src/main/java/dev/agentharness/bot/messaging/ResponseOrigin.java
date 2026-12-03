package dev.agentharness.bot.messaging;

import com.fasterxml.jackson.annotation.JsonValue;

public enum ResponseOrigin {
    TELEGRAM("telegram"),
    WEB("web"),
    SCHEDULER("scheduler");

    private final String value;

    ResponseOrigin(String value) {
        this.value = value;
    }

    @JsonValue
    public String value() {
        return value;
    }
}
