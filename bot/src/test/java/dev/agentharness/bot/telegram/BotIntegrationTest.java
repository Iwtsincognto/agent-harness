package dev.agentharness.bot.telegram;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.pengrad.telegrambot.TelegramBot;
import com.pengrad.telegrambot.model.Update;
import com.pengrad.telegrambot.request.BaseRequest;
import com.pengrad.telegrambot.request.SendMessage;
import com.pengrad.telegrambot.response.SendResponse;
import com.pengrad.telegrambot.utility.BotUtils;
import dev.agentharness.bot.config.RabbitConfig;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.AmqpAdmin;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.amqp.core.MessageProperties;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.testcontainers.containers.RabbitMQContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;

import java.time.Instant;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;

@SpringBootTest(properties = "telegram.bot.token=test-token")
@Testcontainers
class BotIntegrationTest {

    private static final long USER_ID = 123456789L;

    @Container
    @ServiceConnection
    static RabbitMQContainer broker = new RabbitMQContainer("rabbitmq:3.13-management");

    @MockitoBean
    TelegramBot bot;

    @Autowired
    UpdatesRunner runner;
    @Autowired
    RabbitTemplate rabbitTemplate;
    @Autowired
    AmqpAdmin rabbitAdmin;
    @Autowired
    ObjectMapper objectMapper;
    @Autowired
    RabbitConfig.RabbitProperties queues;

    // Сообщения, которые бот пытался отправить в Telegram
    private final List<SendMessage> sent = new CopyOnWriteArrayList<>();

    @BeforeEach
    @SuppressWarnings({"unchecked", "rawtypes"})
    void setUp() {
        sent.clear();
        rabbitAdmin.purgeQueue(queues.tasksQueue());
        rabbitAdmin.purgeQueue(queues.repliesTelegramQueue());

        SendResponse ok = BotUtils.fromJson("{\"ok\":true}", SendResponse.class);
        when(bot.execute(any(BaseRequest.class))).thenAnswer(invocation -> {
            Object request = invocation.getArgument(0);
            if (request instanceof SendMessage sendMessage) {
                sent.add(sendMessage);
                return ok;
            }
            return null;
        });
    }

    @Test
    void textMessageIsPublishedAsTask() throws Exception {
        runner.process(update("hello agent"));

        Message task = rabbitTemplate.receive(queues.tasksQueue(), 5_000);
        assertThat(task).isNotNull();

        JsonNode json = objectMapper.readTree(task.getBody());
        assertThat(json.get("v").asInt()).isEqualTo(1);
        assertThat(json.get("user_id").asLong()).isEqualTo(USER_ID);
        assertThat(json.get("source").asText()).isEqualTo("telegram");
        assertThat(json.get("text").asText()).isEqualTo("hello agent");
        assertThat(Instant.parse(json.get("created_at").asText())).isNotNull();

        MessageProperties props = task.getMessageProperties();
        assertThat(props.getMessageId()).isEqualTo(json.get("task_id").asText());
        assertThat(props.getReceivedDeliveryMode()).isEqualTo(MessageDeliveryMode.PERSISTENT);
        assertThat(props.getContentType()).isEqualTo("application/json");
    }

    @Test
    void commandIsAnsweredLocallyAndNotPublished() {
        runner.process(update("/start"));

        assertThat(sent).hasSize(1);
        assertThat(sent.getFirst().getParameters()).containsEntry("chat_id", USER_ID);
        assertThat(rabbitTemplate.receive(queues.tasksQueue(), 500)).isNull();
    }

    @Test
    void telegramAnswerIsSentToUser() throws Exception {
        publishReply("telegram", "answer", "hi from agent");

        await().atMost(5, TimeUnit.SECONDS).until(() -> !sent.isEmpty());
        assertThat(sent).hasSize(1);
        assertThat(sent.getFirst().getParameters())
                .containsEntry("chat_id", USER_ID)
                .containsEntry("text", "hi from agent");
    }

    @Test
    void webAnswersAndMirroredUserMessagesAreSkipped() throws Exception {
        publishReply("web", "answer", "for web only");
        publishReply("telegram", "user_message", "mirrored request");
        // Очередь читается по порядку: раз пришло третье, первые два уже обработаны
        publishReply("telegram", "answer", "second");

        await().atMost(5, TimeUnit.SECONDS).until(() -> !sent.isEmpty());
        assertThat(sent).hasSize(1);
        assertThat(sent.getFirst().getParameters()).containsEntry("text", "second");
    }

    @Test
    void reminderIsDeliveredWithoutTaskId() throws Exception {
        publishReply("scheduler", "reminder", "Call mom", null);

        await().atMost(5, TimeUnit.SECONDS).until(() -> !sent.isEmpty());
        assertThat(sent).hasSize(1);
        assertThat(sent.getFirst().getParameters())
                .containsEntry("chat_id", USER_ID)
                .containsEntry("text", "Call mom");
    }

    @Test
    void longAnswerIsSplitIntoTelegramSizedParts() throws Exception {
        publishReply("telegram", "answer", "a".repeat(5_000));

        await().atMost(5, TimeUnit.SECONDS).until(() -> sent.size() == 2);
        assertThat(((String) sent.get(0).getParameters().get("text")).length()).isEqualTo(4_096);
        assertThat(((String) sent.get(1).getParameters().get("text")).length()).isEqualTo(904);
    }

    private void publishReply(String origin, String type, String text) throws Exception {
        publishReply(origin, type, text, UUID.randomUUID());
    }

    private void publishReply(String origin, String type, String text, UUID taskId) throws Exception {
        // HashMap, потому что task_id может быть null (напоминания)
        Map<String, Object> reply = new HashMap<>();
        reply.put("v", 1);
        reply.put("reply_id", UUID.randomUUID().toString());
        reply.put("task_id", taskId == null ? null : taskId.toString());
        reply.put("user_id", USER_ID);
        reply.put("origin", origin);
        reply.put("type", type);
        reply.put("text", text);
        reply.put("created_at", "2026-12-02T12:00:03Z");
        Message message = MessageBuilder
                .withBody(objectMapper.writeValueAsBytes(reply))
                .setContentType(MessageProperties.CONTENT_TYPE_JSON)
                .build();
        rabbitTemplate.send(queues.repliesExchange(), "", message);
    }

    private static Update update(String text) {
        String json = """
                {"update_id":1,"message":{"message_id":1,"date":1,
                  "from":{"id":%d,"is_bot":false,"first_name":"Test"},
                  "chat":{"id":%d,"type":"private"},
                  "text":"%s"}}
                """.formatted(USER_ID, USER_ID, text);
        return BotUtils.fromJson(json, Update.class);
    }
}