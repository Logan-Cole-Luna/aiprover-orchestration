# SAT Modulo Symmetries (https://github.com/markirch/sat-modulo-symmetries, MIT): CaDiCaL with a
# canonicity check during search, which generates graphs without isomorphic copies. It backs the
# `--graph` mode of `sat-solve`. The CaDiCaL fork it links is built first, as its
# build-and-install.sh does.
{ pkgs }:
pkgs.stdenv.mkDerivation {
  pname = "sat-modulo-symmetries";
  version = "2026-08-10";
  src = pkgs.fetchFromGitHub {
    owner = "markirch";
    repo = "sat-modulo-symmetries";
    rev = "63958bd09a871e484c59270a1d0f22d482dc5770";
    hash = "sha256-+QKnZb1fQrRGXq4yL4JejzDHRkWMrDGY5jY3yvtLMFs=";
  };
  cadical = pkgs.fetchFromGitHub {
    owner = "markirch";
    repo = "cadical_sms";
    rev = "b023aaf059babf867a7fdfc5fb342d52ffbccb25";
    hash = "sha256-G8tGAqaRy+7SNrYZ0lghD6IAouVQcM0zroaIJyUeWOw=";
  };
  nativeBuildInputs = [ pkgs.cmake ];
  buildInputs = [ pkgs.boost ];
  preConfigure = ''
    rm -rf cadical_sms
    cp -r --no-preserve=mode $cadical cadical_sms
    chmod +x cadical_sms/configure cadical_sms/scripts/*.sh
    (cd cadical_sms && ./configure -fPIC && make -j$NIX_BUILD_CORES)
  '';
}
