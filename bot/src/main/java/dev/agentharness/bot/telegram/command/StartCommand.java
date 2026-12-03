package dev.agentharness.bot.telegram.command;

import com.pengrad.telegrambot.model.Message;
import org.springframework.stereotype.Component;

@Component
public class StartCommand implements Command {

    @Override
    public String command() {
        return "start";
    }

    @Override
    public String description() {
        return "Начать работу";
    }

    @Override
    public String reply(Message message) {
        return "Привет! Я ИИ-ассистент. Напиши мне текст или отправь команду. Список команд: /help";
    }
}
