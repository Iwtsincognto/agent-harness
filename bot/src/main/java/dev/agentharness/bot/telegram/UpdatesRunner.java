package dev.agentharness.bot.telegram;

import com.pengrad.telegrambot.TelegramBot;
import com.pengrad.telegrambot.UpdatesListener;
import com.pengrad.telegrambot.model.Chat;
import com.pengrad.telegrambot.model.Message;
import com.pengrad.telegrambot.model.Update;
import com.pengrad.telegrambot.model.request.ChatAction;
import com.pengrad.telegrambot.request.SendChatAction;
import com.pengrad.telegrambot.request.SendMessage;
import com.pengrad.telegrambot.request.SetMyCommands;
import dev.agentharness.bot.messaging.TaskPublisher;
import dev.agentharness.bot.telegram.command.Command;
import dev.agentharness.bot.telegram.command.CommandRegistry;
import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.context.Scope;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;

import java.util.Optional;
import java.util.UUID;

@Component
public class UpdatesRunner {

    private static final Logger log = LoggerFactory.getLogger(UpdatesRunner.class);

    // Без агента OpenTelemetry трейсер ничего не делает (например, в тестах)
    private final Tracer tracer = GlobalOpenTelemetry.getTracer("dev.agentharness.bot");

    private final TelegramBot bot;
    private final TaskPublisher publisher;
    private final CommandRegistry commands;

    public UpdatesRunner(TelegramBot bot, TaskPublisher publisher, CommandRegistry commands) {
        this.bot = bot;
        this.publisher = publisher;
        this.commands = commands;
    }

    // Long polling: библиотека сама опрашивает getUpdates в фоновом потоке
    @EventListener(ApplicationReadyEvent.class)
    public void start() {
        bot.execute(new SetMyCommands(commands.menu()));

        bot.setUpdatesListener(
                updates -> {
                    updates.forEach(this::process);
                    return UpdatesListener.CONFIRMED_UPDATES_ALL;
                },
                exception -> log.atError()
                        .addKeyValue("cause", exception.getMessage())
                        .log("Updates listener error"));
    }

    /** Корневой спан трейса: от него публикация задачи и дальше ядро. */
    void process(Update update) {
        Span span = tracer.spanBuilder("telegram.update")
                .setAttribute("telegram.update_id", (long) update.updateId())
                .startSpan();
        try (Scope ignored = span.makeCurrent()) {
            handle(update);
        } catch (RuntimeException e) {
            span.recordException(e);
            span.setStatus(StatusCode.ERROR);
            throw e;
        } finally {
            span.end();
        }
    }

    private void handle(Update update) {
        Span span = Span.current();
        Message message = update.message();
        // Поддерживается только текст из личных чатов
        if (message == null || message.text() == null || message.from() == null
                || message.chat().type() != Chat.Type.Private) {
            span.setAttribute("telegram.update.kind", "ignored");
            return;
        }

        span.setAttribute("telegram.user_id", message.from().id());
        if (message.text().startsWith("/")) {
            span.setAttribute("telegram.update.kind", "command");
            handleCommand(message);
        } else {
            span.setAttribute("telegram.update.kind", "text");
            handleText(message, update.updateId());
        }
    }

    private void handleCommand(Message message) {
        Optional<Command> command = commands.find(message.text());
        String name = command.map(Command::command).orElse("unknown");
        Span.current().setAttribute("telegram.command", name);

        String reply = command
                .map(c -> c.reply(message))
                .orElse("Неизвестная команда. Список команд: /help");
        bot.execute(new SendMessage(message.chat().id(), reply));
        log.atInfo()
                .addKeyValue("user_id", message.from().id())
                .addKeyValue("command", name)
                .log("Command handled");
    }

    private void handleText(Message message, int updateId) {
        long userId = message.from().id();
        long chatId = message.chat().id();

        try {
            bot.execute(new SendChatAction(chatId, ChatAction.typing));
            UUID taskId = publisher.publish(userId, message.text(), updateId);
            log.atInfo()
                    .addKeyValue("task_id", taskId)
                    .addKeyValue("user_id", userId)
                    .log("Task published");
        } catch (Exception e) {
            Span.current().recordException(e);
            Span.current().setStatus(StatusCode.ERROR);
            log.atError()
                    .addKeyValue("user_id", userId)
                    .addKeyValue("cause", e.getMessage())
                    .log("Cannot publish task");
            bot.execute(new SendMessage(chatId, "Сервис временно недоступен, попробуйте позже."));
        }
    }
}