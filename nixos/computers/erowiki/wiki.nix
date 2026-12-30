# Every wiki on this host. They share one MediaWiki install (version, extensions,
# skins) and one PHP pool, because 1GB does not fit a stack for each. Each has its
# own hostname, database, uploads, cache, secrets and settings. To add one, see
# the README.
#
# services.mediawiki only knows about a single wiki. It still provides the
# package, the PHP pool, the user and the base LocalSettings.php; the parts that
# differ between wikis (database, vhost, install/update) are done here.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  inherit (config.erowiki) wikis;
  mw = config.services.mediawiki;
  pool = config.services.phpfpm.pools.mediawiki;
  webroot = "${mw.finalPackage}/share/mediawiki";
  dbSocket = "/run/mysqld/mysqld.sock";
  # The first and the last are where the module puts them.
  stateDir = "/var/lib/mediawiki";
  secretsDir = "/var/lib/mediawiki-secrets";
  cacheDir = "/var/cache/mediawiki";

  uploadsDirOf = name: "${stateDir}/${name}/uploads";
  cacheDirOf = name: "${cacheDir}/${name}";
  secretsFileOf = name: "${secretsDir}/${name}.php";

  # Fails the build on a syntax error, instead of taking the wikis down.
  checkedPhp =
    file:
    pkgs.runCommand (baseNameOf file) { nativeBuildInputs = [ mw.phpPackage ]; } ''
      php --syntax-check ${file}
      cp ${file} $out
    '';

  # What differs between the wikis, as a PHP file that returns an array by wiki
  # name. PHP keeps it compiled in memory, unlike JSON, and var_export takes care
  # of the quoting. It is world-readable, so no secrets.
  wikisPhp =
    pkgs.runCommand "wikis.php"
      {
        nativeBuildInputs = [ mw.phpPackage ];
        passAsFile = [ "wikis" ];
        wikis = builtins.toJSON (
          lib.mapAttrs (name: wiki: {
            inherit (wiki)
              siteName
              database
              logo
              defaultSkin
              footerLinks
              requiredSecrets
              ;
            server = "https://${wiki.hostName}";
            uploadDirectory = uploadsDirOf name;
            cacheDirectory = cacheDirOf name;
            secretsFile = secretsFileOf name;
            settings = if wiki.settings == null then null else "${checkedPhp wiki.settings}";
          }) wikis
        );
      }
      ''
        php -r '
          $wikis = json_decode( file_get_contents( $argv[1] ), true, 512, JSON_THROW_ON_ERROR );
          echo "<?php\nreturn ", var_export( $wikis, true ), ";\n";
        ' "$wikisPath" > $out
      '';
in
{
  options.erowiki.wikis = lib.mkOption {
    default = { };
    description = "Wikis to host, by name. The name is also what `--wiki` takes.";
    type = lib.types.attrsOf (
      lib.types.submodule (
        { name, ... }:
        {
          options = {
            hostName = lib.mkOption {
              type = lib.types.str;
              default = "${name}.${config.erowiki.domain}";
            };
            siteName = lib.mkOption {
              type = lib.types.str;
              description = "Title of the wiki. It also names the project namespace.";
            };
            database = lib.mkOption {
              type = lib.types.strMatching "[a-z0-9_]+";
              default = "wiki_${lib.replaceStrings [ "-" ] [ "_" ] name}";
            };
            logo = lib.mkOption {
              type = lib.types.str;
              default = "/w/resources/assets/wiki.png";
              description = "URL of the logo. /w/images/ is the wiki's uploads directory.";
            };
            defaultSkin = lib.mkOption {
              type = lib.types.str;
              default = "vector-2022";
            };
            footerLinks = lib.mkOption {
              default = [ ];
              description = "Extra links for the page footer, in order.";
              type = lib.types.listOf (
                lib.types.submodule {
                  options = {
                    name = lib.mkOption { type = lib.types.str; };
                    url = lib.mkOption { type = lib.types.str; };
                  };
                }
              );
            };
            requiredSecrets = lib.mkOption {
              type = lib.types.listOf (lib.types.strMatching "wg[A-Za-z0-9]+");
              description = ''
                PHP variables, without the $, that the wiki's secrets file has to set.
                No wiki starts until all of them do. Adds to the Turnstile keys, which
                every wiki needs.
              '';
            };
            settings = lib.mkOption {
              type = lib.types.nullOr lib.types.path;
              default = null;
              description = "PHP file for anything the options do not cover, loaded after wiki-common.php.";
            };
          };
          config.requiredSecrets = [
            "wgTurnstileSiteKey"
            "wgTurnstileSecretKey"
          ];
        }
      )
    );
  };

  config = {
    services.mediawiki = {
      enable = true;
      # The vhosts are below.
      webserver = "none";
      # Required by the module, but only used by the init script replaced below.
      passwordFile = "/dev/null";
      # Set for each wiki in extraConfig.
      uploadsDir = null;

      # createLocally only allows one database, named "mediawiki". The user of
      # that name logs in over the socket without a password.
      database = {
        type = "mysql";
        createLocally = false;
        socket = dbSocket;
      };

      # null = bundled with the MediaWiki tarball, just enable it.
      extensions = {
        CategoryTree = null;
        ConfirmEdit = null;
        ImageMap = null;
        MultimediaViewer = null;
        Nuke = null;
        PageImages = null;
        ParserFunctions = null;
        Poem = null;
        ReplaceText = null;
        Scribunto = null;
        TemplateData = null;
        TextExtracts = null;
        VisualEditor = null;
        WikiEditor = null;

        PortableInfobox = pkgs.fetchFromGitHub {
          owner = "Universal-Omega";
          repo = "PortableInfobox";
          rev = "a63e0a542c3f40b62af65eb16e34bd2b056d92bf"; # main
          hash = "sha256-wIR+lLKOpVvmhI/X3r3HdWey4OkgpsKjlQdx728lLR8=";
        };
        DarkMode = pkgs.fetchFromGitHub {
          owner = "wikimedia";
          repo = "mediawiki-extensions-DarkMode";
          rev = "6e20a5cdc2908de50f7ad9944ad63e78d16b09a4"; # REL1_46
          hash = "sha256-X3PC30kZRUSDzoSP60mWXAclw8NfQxi6uJab+qTEFfQ=";
        };
      };
      skins = {
        Cosmos = pkgs.fetchFromGitHub {
          owner = "wikimedia";
          repo = "mediawiki-skins-Cosmos";
          rev = "59743de6845e732cd8267f1a714863dcd9718032"; # REL1_46
          hash = "sha256-5LInoF4DChGxCj236BRD7C34McvXZuV1c4EYRPEM6wA=";
        };
      };

      # Sized for 1GB. The Docker setup capped Apache at 10 workers; php-fpm
      # workers are lighter but each can still reach memory_limit.
      poolConfig = {
        "pm" = "dynamic";
        "pm.max_children" = 6;
        "pm.start_servers" = 2;
        "pm.min_spare_servers" = 1;
        "pm.max_spare_servers" = 3;
        "pm.max_requests" = 500;
      };

      extraConfig = ''
        # Which wiki this is: nginx sets the variable, --wiki sets the constant.
        # There is no default, so that a maintenance script cannot run against
        # the wrong wiki by accident.
        $erowikiName = defined( 'MW_WIKI_NAME' ) ? MW_WIKI_NAME : ( $_SERVER['MW_WIKI_NAME'] ?? "" );
        $erowikiSites = require "${wikisPhp}";
        if ( !isset( $erowikiSites[$erowikiName] ) ) {
          fwrite( fopen( 'php://stderr', 'w' ),
            "Unknown wiki '$erowikiName'. Use --wiki with one of: " .
            implode( ', ', array_keys( $erowikiSites ) ) . "\n" );
          exit( 1 );
        }
        $erowikiSite = $erowikiSites[$erowikiName];

        $wgSitename = $erowikiSite['siteName'];
        $wgServer = $erowikiSite['server'];
        $wgDBname = $erowikiSite['database'];
        $wgEnableUploads = true;
        $wgUploadDirectory = $erowikiSite['uploadDirectory'];
        $wgCacheDirectory = $erowikiSite['cacheDirectory'];
        # The module generates one key for the host; derive one for each wiki.
        $wgSecretKey = hash_hmac( 'sha256', $erowikiName, $wgSecretKey );

        # These match the locations in the vhosts.
        $wgScriptPath = "/w";
        $wgResourceBasePath = $wgScriptPath;
        $wgArticlePath = "/wiki/$1";
        $wgUsePathInfo = true;

        $wgScribuntoEngineConf['luastandalone']['luaPath'] = "${pkgs.lua5_1}/bin/lua";
        require_once "${checkedPhp ./wiki-common.php}";
        if ( $erowikiSite['settings'] !== null ) {
          require_once $erowikiSite['settings'];
        }

        # Keys that must not land in the world-readable nix store. See the README.
        # mediawiki-init has checked that the file is there and complete.
        require_once $erowikiSite['secretsFile'];
      '';
    };

    services.phpfpm.pools.mediawiki.phpOptions = {
      upload_max_filesize = "20M";
      post_max_size = "21M";
      memory_limit = "256M";
      max_execution_time = 300;
    };

    # The module's script only handles one wiki. Like the original, this creates
    # the tables if the database is empty and then runs the schema updates.
    # Nothing is touched until the secrets of every wiki are in place. After that
    # each wiki is tried, so that all the failures show up at once.
    systemd.services.mediawiki-init = {
      after = [ "mysql.service" ];
      # Otherwise every restart of PHP would run it again.
      serviceConfig.RemainAfterExit = true;
      script = lib.mkForce ''
        ${mw.phpPackage}/bin/php ${checkedPhp ./check-secrets.php} ${wikisPhp} || exit 1

        run() {
          ${mw.phpPackage}/bin/php ${webroot}/maintenance/run.php "$@"
        }
        random() {
          (umask 077; tr -dc A-Za-z0-9 </dev/urandom 2>/dev/null | head -c "$1" >"$2")
        }

        init_wiki() {
          local name=$1 database=$2 siteName=$3
          local conf=(--conf ${pool.phpEnv.MEDIAWIKI_CONFIG} --wiki "$name")
          local password=${stateDir}/$name/admin-password

          if echo "exit( \$this->getPrimaryDB()->tableExists( 'user' ) ? 1 : 0 );" | run eval "''${conf[@]}"; then
            test -s "$password" || random 32 "$password" || return 1
            run ${webroot}/maintenance/install.php \
              --confpath /tmp \
              --scriptpath /w \
              --dbtype mysql \
              --dbserver localhost:${dbSocket} \
              --dbname "$database" \
              --dbuser ${mw.database.user} \
              --passfile "$password" \
              "$siteName" admin || return 1
          fi
          run ${webroot}/maintenance/update.php "''${conf[@]}" --quick --skip-external-dependencies
        }

        test -s ${stateDir}/secret.key || random 64 ${stateDir}/secret.key

        failed=0
        ${lib.concatStrings (
          lib.mapAttrsToList (name: wiki: ''
            init_wiki ${
              lib.escapeShellArgs [
                name
                wiki.database
                wiki.siteName
              ]
            } || { echo "Setting up ${name} failed" >&2; failed=1; }
          '') wikis
        )}
        exit $failed
      '';
    };

    # All the wikis stay down if any of them is not set up correctly. nginx still
    # runs, so the rest of the site is not affected.
    systemd.services.phpfpm-mediawiki = {
      requires = [ "mediawiki-init.service" ];
      after = [ "mediawiki-init.service" ];
    };

    services.nginx.virtualHosts = lib.mapAttrs' (
      name: wiki:
      lib.nameValuePair wiki.hostName {
        forceSSL = true;
        enableACME = true;
        redirectCode = 308;
        root = webroot;
        extraConfig = ''
          client_max_body_size 21M;
        '';
        # The same as the module's own nginx vhost, except for MW_WIKI_NAME and
        # the uploads path.
        locations = {
          "= /".return = "301 /wiki/";
          "/wiki/".extraConfig = ''
            rewrite ^/wiki/(?<pagename>.*)$ /w/index.php;
          '';
          "~ ^/w/(index|load|api|thumb|opensearch_desc|rest|img_auth)\\.php$".extraConfig = ''
            rewrite ^/w/(.*) /$1 break;
            include ${config.services.nginx.package}/conf/fastcgi.conf;
            fastcgi_param MW_WIKI_NAME ${name};
            fastcgi_index index.php;
            fastcgi_pass unix:${pool.socket};
          '';
          "/w/rest.php/".tryFiles = "$uri $uri/ /w/rest.php?$query_string";
          "/w/images/".alias = "${uploadsDirOf name}/";
          "/w/images/deleted".extraConfig = ''
            deny all;
          '';
          "~ ^/w/resources/(assets|lib|src)".extraConfig = ''
            rewrite ^/w(/.*) $1 break;
            add_header Cache-Control "public";
            expires 7d;
          '';
          "~ ^/w/(skins|extensions)/.+\\.(css|js|gif|jpg|jpeg|png|svg|wasm|ttf|woff|woff2)$".extraConfig = ''
            rewrite ^/w(/.*) $1 break;
            add_header Cache-Control "public";
            expires 7d;
          '';
          "/".return = "404";
        };
      }
    ) wikis;

    # For the PHP socket and the uploads.
    users.users.${config.services.nginx.user}.extraGroups = [ "mediawiki" ];

    # The secrets are copied in by hand as root (see the README); this fixes up
    # their ownership on every boot. Root-owned with group read, and deliberately
    # not under /var/lib/mediawiki: tmpfiles refuses to touch a root-owned file
    # inside a directory another user owns, and the wikis only need to read them.
    systemd.tmpfiles.rules = [
      "d ${secretsDir} 0750 root mediawiki - -"
    ]
    ++ lib.concatMap (name: [
      "d ${stateDir}/${name} 0750 mediawiki mediawiki - -"
      "d ${uploadsDirOf name} 0750 mediawiki mediawiki - -"
      "d ${cacheDirOf name} 0750 mediawiki mediawiki - -"
      "z ${secretsFileOf name} 0640 root mediawiki - -"
    ]) (lib.attrNames wikis);

    services.mysql = {
      enable = true;
      ensureDatabases = lib.mapAttrsToList (_: wiki: wiki.database) wikis;
      ensureUsers = [
        {
          name = mw.database.user;
          ensurePermissions = lib.mapAttrs' (
            _: wiki: lib.nameValuePair "${wiki.database}.*" "ALL PRIVILEGES"
          ) wikis;
        }
      ];
      # Newest MariaDB LTS in nixpkgs. Production runs 13.0 from the Docker
      # image, and a newer data directory cannot be opened by an older server,
      # so the move is a mysqldump + restore, never a copy of /var/lib/mysql.
      package = pkgs.mariadb_118;
      settings.mysqld = {
        # The wiki and the backup job use the unix socket.
        bind-address = "127.0.0.1";
        innodb_buffer_pool_size = "128M";
        key_buffer_size = "8M";
        aria_pagecache_buffer_size = "16M";
        max_connections = 30;
        table_open_cache = 400;
        performance_schema = "OFF";
      };
    };

    # Nightly dumps to /var/backup/mysql/<database>.gz (overwritten each night).
    services.mysqlBackup = {
      enable = true;
      databases = lib.mapAttrsToList (_: wiki: wiki.database) wikis;
      calendar = "03:15:00";
    };
  };
}
