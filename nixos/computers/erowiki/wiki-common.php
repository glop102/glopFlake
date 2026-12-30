<?php
// Settings shared by every wiki on this host, mostly carried over from the Docker
// LocalSettings.php. Loaded after the paths, database and secret key are set
// (wiki.nix), and before the wiki's own settings file, if it has one, which can
// override anything here. $erowikiSite has the wiki's options from wiki.nix.

// Off until there is a way to send it: the droplet has no sendmail and $wgSMTP
// is not set. The email settings below do nothing until this is true.
$wgEnableEmail = false;
$wgEnableUserEmail = false;
$wgEmergencyContact = "webmaster@erowiki.net";
$wgPasswordSender = "webmaster@erowiki.net";
$wgEnotifUserTalk = true;
$wgEnotifWatchlist = true;
$wgEmailAuthentication = true;

$wgDBTableOptions = "ENGINE=InnoDB, DEFAULT CHARSET=binary";
$wgMainCacheType = CACHE_ACCEL;
$wgUseInstantCommons = true;
$wgShowExceptionDetails = false;
$wgDeprecationReleaseLimit = "1.x";

$wgGroupPermissions['*']['edit'] = false;

$wgLogos = [ '1x' => $erowikiSite['logo'] ];
$wgDefaultSkin = $erowikiSite['defaultSkin'];
$wgHooks['SkinAddFooterLinks'][] = static function ( Skin $skin, string $key, array &$footerlinks ) use ( $erowikiSite ) {
	if ( $key !== 'places' ) {
		return;
	}
	foreach ( $erowikiSite['footerLinks'] as $link ) {
		// "Patreon(MC)" becomes patreon_mc, which ends up in the HTML id.
		$id = trim( preg_replace( '/[^a-z0-9]+/', '_', strtolower( $link['name'] ) ), '_' );
		$footerlinks[$id] = \MediaWiki\Html\Html::element( 'a',
			[
				'href' => $link['url'],
				'rel' => 'noreferrer noopener',
			],
			$link['name']
		);
	}
};

$wgVectorResponsive = true;
$wgVectorDefaultSkinVersion = '2';
$wgVectorShowSkinPreferences = true;

// The module loads ConfirmEdit itself; this adds the Turnstile captcha
// module. $wgTurnstileSiteKey / $wgTurnstileSecretKey come from the wiki's secrets file.
wfLoadExtension( 'ConfirmEdit/Turnstile' );
// Loading the module only makes it available. Without this ConfirmEdit keeps
// its default, a trivial arithmetic question that spam bots solve.
$wgCaptchaClass = 'Turnstile';

// Some spammers still get through Turnstile (it looks like paid solving), and
// each one creates a single page right after signing up: a User: page with a
// link, or a junk article. New accounts may edit existing pages but cannot
// create pages until autoconfirmed. Kept deliberately low to start; raise the
// age/count if spam continues.
// Rights add up across groups. Both '*' and 'user' grant createpage and
// createtalk by default; talk namespaces use createtalk instead of createpage.
$wgGroupPermissions['*']['createpage'] = false;
$wgGroupPermissions['user']['createpage'] = false;
$wgGroupPermissions['autoconfirmed']['createpage'] = true;
$wgGroupPermissions['*']['createtalk'] = false;
$wgGroupPermissions['user']['createtalk'] = false;
$wgGroupPermissions['autoconfirmed']['createtalk'] = true;
$wgAutoConfirmAge = 1 * 86400; // 1 day
$wgAutoConfirmCount = 1;       // 1 edit
// Captcha on page creation too. Autoconfirmed users skip all captchas;
// ConfirmEdit only exempts bots and sysops by default.
$wgCaptchaTriggers['create'] = true;
$wgGroupPermissions['autoconfirmed']['skipcaptcha'] = true;
