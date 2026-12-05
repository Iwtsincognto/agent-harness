package dev.agentharness.bot.messaging;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.pengrad.telegrambot.TelegramBot;
import com.pengrad.telegrambot.request.SendMessage;
import com.pengrad.telegrambot.response.SendResponse;
import dev.agentharness.bot.config.RabbitConfig;
import dev.agentharness.bot.telegram.TextSplitter;
import io.opentelemetry.api.trace.Span;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.AmqpRejectAndDontRequeueException;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.stereotype.Component;

import java.io.IOException;

@Component
public class ReplyListener {

    private static final Logger log = LoggerFactory.getLogger(ReplyListener.class);
    private static final int TELEGRAM_LIMIT = 4096;

    private final TelegramBot bot;
    private final ObjectMapper objectMapper;

    public ReplyListener(TelegramBot bot, ObjectMapper objectMapper) {
        this.bot = bot;
        this.objectMapper = objectMapper;
    }

    @RabbitListener(queues = "${bot.rabbit.replies-telegram-queue}")
    public void onReply(Message amqpMessage) {
        ReplyMessage reply = parse(amqpMessage);

        Span span = Span.current();
        span.setAttribute("reply.type", reply.type().value());
        span.setAttribute("reply.origin", reply.origin().value());
        span.setAttribute("telegram.user_id", reply.userId());
        if (reply.taskId() != null) {
            span.setAttribute("task_id", reply.taskId().toString());
        }

        if (!shouldDeliver(reply)) {
            span.setAttribute("reply.delivered", false);
            // Returning normally acknowledges the message
            return;
        }

        // In private chats chat_id equals user_id
        for (String part : TextSplitter.split(reply.text(), TELEGRAM_LIMIT)) {
            SendResponse response = bot.execute(new SendMessage(reply.userId(), part));
            if (!response.isOk()) {
                throw new IllegalStateException("Telegram error: " + response.description());
            }
        }
        span.setAttribute("reply.delivered", true);
        log.atInfo()
                .addKeyValue("task_id", reply.taskId())
                .addKeyValue("type", reply.type().value())
                .log("Reply delivered");
    }

    /**
     * Answers and errors are shown only for the bot's own requests, reminders always,
     * mirrored user messages never (they are meant for the web UI).
     */
    private boolean shouldDeliver(ReplyMessage reply) {
        return switch (reply.type()) {
            case ANSWER, ERROR -> reply.origin() == ResponseOrigin.TELEGRAM;
            case REMINDER -> true;
            case USER_MESSAGE -> false;
        };
    }

    private ReplyMessage parse(Message amqpMessage) {
        try {
            return objectMapper.readValue(amqpMessage.getBody(), ReplyMessage.class);
        } catch (IOException e) {
            // Malformed messages must not be retried
            throw new AmqpRejectAndDontRequeueException("Malformed reply message", e);
        }
    }
}