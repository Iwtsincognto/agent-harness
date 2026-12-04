package dev.agentharness.bot.messaging;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.agentharness.bot.config.RabbitConfig;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.amqp.core.MessageProperties;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.UUID;

@Component
public class TaskPublisher {

    private static final long CONFIRM_TIMEOUT_MS = 5_000;

    private final RabbitTemplate rabbitTemplate;
    private final ObjectMapper objectMapper;
    private final RabbitConfig.RabbitProperties props;

    public TaskPublisher(RabbitTemplate rabbitTemplate,
                         ObjectMapper objectMapper,
                         RabbitConfig.RabbitProperties props) {
        this.rabbitTemplate = rabbitTemplate;
        this.objectMapper = objectMapper;
        this.props = props;
    }

    /**
     * Публикует задачу в очередь и ждёт подтверждения брокера.
     * Заголовок traceparent добавит Java-агент OpenTelemetry.
     */
    public UUID publish(long userId, String text, int updateId) {
        TaskMessage task = new TaskMessage(
                TaskMessage.VERSION,
                taskIdFor(updateId),
                userId,
                TaskOrigin.TELEGRAM,
                text,
                Instant.now());

        Message message = MessageBuilder
                .withBody(toJson(task))
                .setContentType(MessageProperties.CONTENT_TYPE_JSON)
                .setContentEncoding("UTF-8")
                .setMessageId(task.taskId().toString())
                .setDeliveryMode(MessageDeliveryMode.PERSISTENT)
                .build();

        // Default exchange маршрутизирует по имени очереди
        rabbitTemplate.invoke(ops -> {
            ops.send("", props.tasksQueue(), message);
            ops.waitForConfirmsOrDie(CONFIRM_TIMEOUT_MS);
            return null;
        });
        return task.taskId();
    }

    /**
     * Детерминированный id: повторная доставка того же update из Telegram
     * даст тот же task_id, и ядро отсечёт дубль.
     */
    static UUID taskIdFor(int updateId) {
        return UUID.nameUUIDFromBytes(("telegram-update:" + updateId).getBytes(StandardCharsets.UTF_8));
    }

    private byte[] toJson(TaskMessage task) {
        try {
            return objectMapper.writeValueAsBytes(task);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("Cannot serialize task", e);
        }
    }
}