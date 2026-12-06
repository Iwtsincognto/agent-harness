# Build stage
FROM maven:3.9-eclipse-temurin-25 AS build
WORKDIR /app
COPY pom.xml .
RUN mvn -B -q dependency:go-offline
COPY src ./src
RUN mvn -B -q package -DskipTests

# Runtime stage
FROM eclipse-temurin:25-jre
WORKDIR /app
RUN useradd --system --uid 1001 app

# Агент OpenTelemetry: версия и контрольная сумма
RUN mkdir -p /otel
ADD --checksum=sha256:d48673b2ff956b26d809bc34243649913d4eefd9191c4e175b686da633e0134b \
    --chmod=644 \
    https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/download/v2.31.0/opentelemetry-javaagent.jar \
    /otel/opentelemetry-javaagent.jar

COPY --from=build /app/target/*.jar app.jar
USER app
ENTRYPOINT ["java", "-javaagent:/otel/opentelemetry-javaagent.jar", "-jar", "app.jar"]