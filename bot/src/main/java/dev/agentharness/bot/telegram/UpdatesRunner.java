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
import dev.agentharness.bot.telegram.command.CommandRegistry;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;

import java.util.UUID;

@Component
public class UpdatesRunner {

    private static final Logger log = LoggerFactory.getLogger(UpdatesRunner.class);

    private final TelegramBot bot;
    private final TaskPublisher publisher;
    private final CommandRegistry commands;

    public UpdatesRunner(TelegramBot bot, TaskPublisher publisher, CommandRegistry commands) {
        this.bot = bot;
        this.publisher = publisher;
        this.commands = commands;
    }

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

    void process(Update update) {
        Message message = update.message();
        if (message == null || message.text() == null || message.from() == null
                || message.chat().type() != Chat.Type.Private) {
            return;
        }

        if (message.text().startsWith("/")) {
            handleCommand(message);
        } else {
            handleText(message);
        }
    }

    private void handleCommand(Message message) {
        String reply = commands.find(message.text())
                .map(command -> command.reply(message))
                .orElse("Неизвестная команда. Список команд: /help");
        bot.execute(new SendMessage(message.chat().id(), reply));
    }

    private void handleText(Message message) {
        long userId = message.from().id();
        long chatId = message.chat().id();

        try {
            bot.execute(new SendChatAction(chatId, ChatAction.typing));
            UUID taskId = publisher.publish(userId, message.text());
            log.atInfo()
                    .addKeyValue("task_id", taskId)
                    .addKeyValue("user_id", userId)
                    .log("Task published");
        } catch (Exception e) {
            log.atError()
                    .addKeyValue("user_id", userId)
                    .addKeyValue("cause", e.getMessage())
                    .log("Cannot publish task");
            bot.execute(new SendMessage(chatId, "Сервис временно недоступен, попробуйте позже."));
        }
    }
}
