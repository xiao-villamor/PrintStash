use std::sync::Arc;

use anyhow::Result;
use sha2::{Digest, Sha256};
use tokio_rustls::{
    TlsConnector,
    rustls::{
        CertificateError, ClientConfig, DigitallySignedStruct, Error, RootCertStore,
        SignatureScheme,
        client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier},
        crypto::{aws_lc_rs::default_provider, verify_tls12_signature, verify_tls13_signature},
        pki_types::{CertificateDer, ServerName, UnixTime, pem::PemObject},
        version::{TLS12, TLS13},
    },
};

use super::Config;

// Some devices have no DNS SAN and sign their own FTPS certificate. An
// operator can bind the exact leaf for each port instead of trusting a CA.
// The TLS proof of possession is still checked by rustls in both modes.
#[derive(Debug)]
struct DevicePin(String);

impl ServerCertVerifier for DevicePin {
    fn verify_server_cert(
        &self,
        leaf: &CertificateDer<'_>,
        _: &[CertificateDer<'_>],
        _: &ServerName<'_>,
        _: &[u8],
        now: UnixTime,
    ) -> Result<ServerCertVerified, Error> {
        let hash = format!("{:x}", Sha256::digest(leaf.as_ref()));
        if !self.0.eq_ignore_ascii_case(&hash) {
            return Err(Error::InvalidCertificate(
                CertificateError::ApplicationVerificationFailure,
            ));
        }
        let (_, cert) = x509_parser::parse_x509_certificate(leaf.as_ref())
            .map_err(|_| Error::InvalidCertificate(CertificateError::BadEncoding))?;
        let epoch = now.as_secs() as i64;
        if epoch < cert.validity().not_before.timestamp() {
            return Err(Error::InvalidCertificate(CertificateError::NotValidYet));
        }
        if epoch > cert.validity().not_after.timestamp() {
            return Err(Error::InvalidCertificate(CertificateError::Expired));
        }
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, Error> {
        verify_tls12_signature(
            message,
            cert,
            dss,
            &default_provider().signature_verification_algorithms,
        )
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, Error> {
        verify_tls13_signature(
            message,
            cert,
            dss,
            &default_provider().signature_verification_algorithms,
        )
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        default_provider()
            .signature_verification_algorithms
            .supported_schemes()
    }
}

impl Config {
    pub(super) async fn tls(&self, ftps: bool) -> Result<TlsConnector> {
        let versions = [&TLS13, &TLS12];
        let builder = ClientConfig::builder_with_provider(default_provider().into())
            .with_protocol_versions(if ftps { &versions[1..] } else { &versions })?;
        let builder = if let Some(path) = &self.ca_file {
            let mut roots = RootCertStore::empty();
            for cert in CertificateDer::pem_slice_iter(&tokio::fs::read(path).await?) {
                roots.add(cert?)?;
            }
            builder.with_root_certificates(roots)
        } else {
            let pin = if ftps {
                &self.ftps_sha256
            } else {
                &self.mqtt_sha256
            };
            let pin = pin
                .clone()
                .ok_or_else(|| anyhow::anyhow!("missing certificate pin"))?;
            builder
                .dangerous()
                .with_custom_certificate_verifier(Arc::new(DevicePin(pin)))
        };
        Ok(TlsConnector::from(Arc::new(builder.with_no_client_auth())))
    }
}
