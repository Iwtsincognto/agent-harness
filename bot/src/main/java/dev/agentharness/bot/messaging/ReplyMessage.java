package dev.agentharness.bot.messaging;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;

import java.time.Instant;
import java.util.UUID;

@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReplyMessage(
        int v,
        UUID replyId,
        UUID taskId,
        long userId,
        ResponseOrigin origin,
        ReplyType type,
        String text,
        Instant createdAt
) {
}
