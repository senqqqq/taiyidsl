"""A single active-high qCMOS trigger. No illumination or camera RPC."""

from artiq.experiment import HasEnvironment, delay, kernel


class Imaging(HasEnvironment):
    def build(self, pulse_width_s):
        self.setattr_device("core")
        self.setattr_device("ttl_Orca_Cam")
        self.pulse_width_s = pulse_width_s

    @kernel
    def take_image(self):
        self.ttl_Orca_Cam.on()
        delay(self.pulse_width_s)
        self.ttl_Orca_Cam.off()
