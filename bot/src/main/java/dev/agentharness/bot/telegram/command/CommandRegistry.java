package dev.agentharness.bot.telegram.command;

import com.pengrad.telegrambot.model.BotCommand;
import org.springframework.stereotype.Component;

import java.util.*;
import java.util.function.Function;
import java.util.stream.Collectors;

@Component
public class CommandRegistry {

    private final Map<String, Command> commands;

    public CommandRegistry(List<Command> commands) {
        this.commands = commands.stream()
                .collect(Collectors.toUnmodifiableMap(Command::command, Function.identity()));
    }

    public Optional<Command> find(String text) {
        String name = text.split("\\s+", 2)[0].substring(1);
        int at = name.indexOf('@');
        if (at >= 0) {
            name = name.substring(0, at);
        }
        return Optional.ofNullable(commands.get(name.toLowerCase(Locale.ROOT)));
    }

    public Collection<Command> all() {
        return commands.values().stream()
                .sorted(Comparator.comparing(Command::command))
                .toList();
    }

    public BotCommand[] menu() {
        return all().stream()
                .map(c -> new BotCommand(c.command(), c.description()))
                .toArray(BotCommand[]::new);
    }
}
