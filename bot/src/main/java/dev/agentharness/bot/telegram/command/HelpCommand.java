package dev.agentharness.bot.telegram.command;

import com.pengrad.telegrambot.model.Message;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Component;

import java.util.stream.Collectors;

@Component
public class HelpCommand implements Command {

    private final ObjectProvider<CommandRegistry> registry;

    public HelpCommand(ObjectProvider<CommandRegistry> registry) {
        this.registry = registry;
    }

    @Override
    public String command() {
        return "help";
    }

    @Override
    public String description() {
        return "Список команд";
    }

    @Override
    public String reply(Message message) {
        String list = registry.getObject().all().stream()
                .map(c -> "/" + c.command() + " — " + c.description())
                .collect(Collectors.joining("\n"));
        return "Любой обычный текст я передаю ИИ-ассистенту.\n\nКоманды:\n" + list;
    }
}
