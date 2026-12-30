<?php
// Run by mediawiki-init before any wiki is set up: php check-secrets.php <wikis.php>
// Checks that the secrets file of every wiki exists and sets everything in its
// requiredSecrets. All the problems are listed, and any of them fails the unit,
// which keeps PHP from starting. Values must never be printed: this goes to the
// journal.

// The files may have the usual guard against being opened directly.
define( 'MEDIAWIKI', true );

function readSecrets( string $erowikiFile ): array {
	require $erowikiFile;
	return get_defined_vars();
}

function problemsWith( array $wiki ): array {
	$file = $wiki['secretsFile'];
	if ( !is_file( $file ) ) {
		return [ 'is missing' ];
	}
	if ( !is_readable( $file ) ) {
		return [ 'is not readable by the mediawiki user (run systemd-tmpfiles --create)' ];
	}

	ob_start();
	try {
		$secrets = readSecrets( $file );
	} catch ( Throwable $e ) {
		// Not the message, which can quote the file.
		return [ 'fails to load: ' . get_class( $e ) . ' on line ' . $e->getLine() ];
	} finally {
		$output = ob_get_clean();
	}

	$problems = [];
	if ( $output !== '' ) {
		// It would be sent to visitors, secrets included.
		$problems[] = 'prints something (does it start with <?php?)';
	}
	foreach ( $wiki['requiredSecrets'] as $name ) {
		$value = $secrets[$name] ?? null;
		if ( !is_scalar( $value ) || trim( (string)$value ) === '' ) {
			$problems[] = "does not set \$$name";
		}
	}
	return $problems;
}

// A file that calls exit must not count as a success.
$finished = false;
register_shutdown_function( static function () use ( &$finished ) {
	if ( !$finished ) {
		while ( ob_get_level() ) {
			ob_end_clean();
		}
		fwrite( STDERR, "A secrets file stopped the check before it finished\n" );
		exit( 1 );
	}
} );

$failed = false;
foreach ( require $argv[1] as $name => $wiki ) {
	foreach ( problemsWith( $wiki ) as $problem ) {
		fwrite( STDERR, "$name: {$wiki['secretsFile']} $problem\n" );
		$failed = true;
	}
}
$finished = true;
exit( $failed ? 1 : 0 );
