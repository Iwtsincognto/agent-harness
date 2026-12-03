package dev.agentharness.bot.config;

import org.springframework.amqp.core.Binding;
import org.springframework.amqp.core.BindingBuilder;
import org.springframework.amqp.core.FanoutExchange;
import org.springframework.amqp.core.Queue;
import org.springframework.amqp.core.QueueBuilder;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
@EnableConfigurationProperties(RabbitConfig.RabbitProperties.class)
public class RabbitConfig {

    @ConfigurationProperties(prefix = "bot.rabbit")
    public record RabbitProperties(
            String tasksQueue,
            String tasksDlq,
            String repliesExchange,
            String repliesTelegramQueue
    ) {
    }

    @Bean
    public Queue tasksQueue(RabbitProperties props) {
        // Отклонённые задачи уходят в DLQ через default exchange
        return QueueBuilder.durable(props.tasksQueue())
                .deadLetterExchange("")
                .deadLetterRoutingKey(props.tasksDlq())
                .build();
    }

    @Bean
    public Queue tasksDeadLetterQueue(RabbitProperties props) {
        return QueueBuilder.durable(props.tasksDlq()).build();
    }

    @Bean
    public FanoutExchange repliesExchange(RabbitProperties props) {
        return new FanoutExchange(props.repliesExchange(), true, false);
    }

    @Bean
    public Queue repliesTelegramQueue(RabbitProperties props) {
        return QueueBuilder.durable(props.repliesTelegramQueue()).build();
    }

    @Bean
    public Binding repliesTelegramBinding(Queue repliesTelegramQueue, FanoutExchange repliesExchange) {
        return BindingBuilder.bind(repliesTelegramQueue).to(repliesExchange);
    }
}