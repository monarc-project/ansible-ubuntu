<?php
declare(strict_types=1);

// One-shot deployment process. Database administration credentials are never
// mounted in the long-running Apache containers.
umask(0077);
chdir('/var/www/html/monarc');

function runCommand(array $command, ?string $input = null, ?string $output = null): void
{
    $process = proc_open($command, [
        0 => ['file', $input ?? '/dev/null', 'r'],
        1 => $output === null ? STDOUT : ['file', $output, 'w'],
        2 => STDERR,
    ], $pipes);
    if (!is_resource($process) || proc_close($process) !== 0) {
        throw new RuntimeException('Deployment command failed; applications must remain stopped.');
    }
}

function identifier(string $value): string
{
    if (!preg_match('/^[a-z][a-z0-9_]{1,47}$/D', $value)) {
        throw new RuntimeException('Invalid deployment SQL identifier.');
    }
    return '`' . $value . '`';
}

function tableCount(PDO $database, string $schema): int
{
    $query = $database->prepare('SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = ?');
    $query->execute([$schema]);
    return (int) $query->fetchColumn();
}

function requireRestoredSchema(PDO $database, string $schema, array $tables): void
{
    $query = $database->prepare('SELECT table_name FROM information_schema.tables WHERE table_schema = ?');
    $query->execute([$schema]);
    $present = $query->fetchAll(PDO::FETCH_COLUMN);
    foreach ($tables as $table) {
        if (!in_array($table, $present, true)) {
            throw new RuntimeException('Restore ' . $schema . ' including its migration history before deployment; missing ' . $table . '.');
        }
    }
    if ((int) $database->query('SELECT COUNT(*) FROM ' . identifier($schema) . '.phinxlog')->fetchColumn() === 0) {
        throw new RuntimeException('The restored migration history is empty in ' . $schema . '; inspect the dump before running migrations.');
    }
}

try {
    $office = getenv('MONARC_OFFICE');
    if (!in_array($office, ['bo', 'fo'], true)) {
        throw new RuntimeException('Select MONARC_OFFICE bo or fo.');
    }
    $common = (string) getenv('MONARC_COMMON_DATABASE');
    $master = (string) getenv('MONARC_BO_DATABASE');
    $client = (string) getenv('MONARC_FO_DATABASE');
    foreach ([$common, $master, $client] as $schema) {
        identifier($schema);
    }
    $rootPassword = file_get_contents('/run/secrets/db_admin_password');
    if ($rootPassword === false || strlen($rootPassword) < 32) {
        throw new RuntimeException('Missing database administration secret.');
    }
    $database = new PDO('mysql:host=db;port=3306;charset=utf8mb4', 'root', $rootPassword, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
    ]);
    putenv('MYSQL_PWD=' . $rootPassword);

    if (($argv[1] ?? '') === 'backup') {
        $directory = '/backups/' . gmdate('Ymd-His') . '-' . bin2hex(random_bytes(3));
        if (!mkdir($directory, 0700)) {
            throw new RuntimeException('Could not create the backup directory.');
        }
        runCommand([
            'mariadb-dump', '--host=db', '--user=root', '--single-transaction',
            '--routines', '--events', '--databases', $common, $master, $client,
        ], null, $directory . '/databases.sql');
        runCommand(['tar', '-czf', $directory . '/application-data-config.tar.gz', '-C', '/backup-source', '.']);
        file_put_contents($directory . '/COMPLETE', "Database, application data, configuration and secrets backed up.\n");
        echo "Backup complete: ", $directory, PHP_EOL;
        exit(0);
    }

    if (getenv('MONARC_PREPARED_RELEASE') !== '1') {
        throw new RuntimeException('Use a prepared release image, not a source-development image.');
    }
    runCommand([PHP_BINARY, 'tests/released-sources.php']);
    $config = require 'config/autoload/local.php';
    $params = $config['doctrine']['connection']['orm_cli']['params'];
    $schema = $office === 'bo' ? $master : $client;
    if ($params['dbname'] !== $schema || $config['doctrine']['connection']['orm_default']['params']['dbname'] !== $common) {
        throw new RuntimeException('The deployment and application database names disagree.');
    }
    identifier($params['user']);
    $user = $database->quote($params['user']) . "@'%'";
    $password = $database->quote($params['password']);
    $database->exec('CREATE DATABASE IF NOT EXISTS ' . identifier($schema) . ' CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci');
    $database->exec('CREATE USER IF NOT EXISTS ' . $user . ' IDENTIFIED BY ' . $password);
    $database->exec('ALTER USER ' . $user . ' IDENTIFIED BY ' . $password);
    // These are dedicated application accounts. Remove stale privileges before
    // granting this office schema and its exact common-schema permissions.
    $database->exec('REVOKE ALL PRIVILEGES, GRANT OPTION FROM ' . $user);
    $database->exec('GRANT ALL PRIVILEGES ON ' . identifier($schema) . '.* TO ' . $user);

    $initialized = is_file('data/.ansible-initialized');
    $restoring = getenv('MONARC_INITIALIZATION_MODE') === 'restore';
    if ($restoring) {
        requireRestoredSchema($database, $common, ['phinxlog']);
        requireRestoredSchema($database, $schema, ['phinxlog', 'users']);
        if ((int) $database->query('SELECT COUNT(*) FROM ' . identifier($schema) . '.users')->fetchColumn() === 0) {
            throw new RuntimeException('The restored office has no users; import the complete office database.');
        }
    }
    if (!$initialized && !$restoring && !is_file('data/.ansible-initialization-started')) {
        if (tableCount($database, $schema) !== 0) {
            throw new RuntimeException('Refusing to adopt an existing office schema without its deployment state.');
        }
        touch('data/.ansible-initialization-started');
    }

    if ($office === 'bo') {
        $database->exec('CREATE DATABASE IF NOT EXISTS ' . identifier($common) . ' CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci');
        $database->exec('GRANT ALL PRIVILEGES ON ' . identifier($common) . '.* TO ' . $user);
        if (!$restoring && !is_file('data/.ansible-common-bootstrapped')) {
            if (tableCount($database, $common) !== 0) {
                throw new RuntimeException('Common bootstrap is incomplete or unmanaged; restore/inspect it before retrying.');
            }
            foreach (['monarc_structure.sql', 'monarc_data.sql'] as $file) {
                runCommand(['mariadb', '--host=db', '--user=root', $common], 'db-bootstrap/' . $file);
            }
            touch('data/.ansible-common-bootstrapped');
        }
    } else {
        if (tableCount($database, $common) === 0) {
            throw new RuntimeException('BackOffice must initialize the common schema first.');
        }
        $database->exec('GRANT SELECT ON ' . identifier($common) . '.* TO ' . $user);
    }
    putenv('MYSQL_PWD');
    $module = $office === 'bo' ? 'BackOffice' : 'FrontOffice';
    foreach (['Core', $module] as $migrationModule) {
        runCommand([
            'timeout', '600', PHP_BINARY, 'vendor/robmorgan/phinx/bin/phinx',
            'migrate', '-c', 'module/Monarc/' . $migrationModule . '/migrations/phinx.php',
        ]);
    }
    if (!$initialized && !$restoring) {
        if (is_file('data/.ansible-seed-started')) {
            throw new RuntimeException('An initial seed was interrupted; inspect/restore it before retrying.');
        }
        touch('data/.ansible-seed-started');
        runCommand([
            PHP_BINARY, 'vendor/robmorgan/phinx/bin/phinx', 'seed:run',
            '-c', 'module/Monarc/' . $module . '/migrations/phinx.php',
        ]);
        $adminPassword = file_get_contents('/run/secrets/' . $office . '_admin_password');
        if ($adminPassword === false || strlen($adminPassword) < 32) {
            throw new RuntimeException('Missing strong initial administrator password.');
        }
        $update = $database->prepare('UPDATE ' . identifier($schema) . '.users SET password = ? WHERE email = ?');
        $update->execute([password_hash($adminPassword, PASSWORD_BCRYPT), 'admin@admin.localhost']);
        if ($update->rowCount() !== 1) {
            throw new RuntimeException('Expected exactly one initial administrator.');
        }
        touch('data/.ansible-initialized');
        unlink('data/.ansible-seed-started');
    }
    if ($restoring) {
        // Existing users and passwords are retained; only schema migrations run.
        touch('data/.ansible-initialized');
        if ($office === 'bo') {
            touch('data/.ansible-common-bootstrapped');
        }
    }
    echo 'Initialized and migrated ', $module, PHP_EOL;
} catch (Throwable $exception) {
    fwrite(STDERR, $exception->getMessage() . PHP_EOL);
    exit(1);
}
