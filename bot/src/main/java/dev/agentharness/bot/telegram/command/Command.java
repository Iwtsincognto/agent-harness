package dev.agentharness.bot.telegram.command;

import com.pengrad.telegrambot.model.Message;

public interface Command {

    String command();

    String description();

    String reply(Message message);
}
