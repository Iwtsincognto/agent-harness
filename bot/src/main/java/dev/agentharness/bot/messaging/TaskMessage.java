package dev.agentharness.bot.messaging;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;

import java.time.Instant;
import java.util.UUID;

/** Message for queue agent.tasks (task.schema.json). */
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record TaskMessage(
        int v,
        UUID taskId,
        long userId,
        TaskOrigin source,
        String text,
        Instant createdAt
) {
    public static final int VERSION = 1;
}
