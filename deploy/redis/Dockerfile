FROM redis:7.4-alpine
USER redis
# Пароль поступает через стандартный ввод Redis и не виден в аргументах процесса.
CMD ["sh", "-ec", "test -n \"$REDIS_PASSWORD\" && printf 'requirepass %s\\n' \"$REDIS_PASSWORD\" | exec redis-server - --bind 0.0.0.0 -:: --save '' --appendonly no --maxmemory 48mb --maxmemory-policy noeviction"]
