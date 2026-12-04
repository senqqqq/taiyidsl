"""Synthetic RTIO lines for the native camera lesson."""

from artiq.experiment import HasEnvironment, delay, kernel, us


class Imaging(HasEnvironment):
    def build(self):
        self.setattr_device("core")
        self.setattr_device("native_camera")
        self.setattr_device("imaging_light")

    @kernel
    def initialize(self):
        self.native_camera.off()
        self.imaging_light.off()

    @kernel
    def clear(self):
        self.native_camera.on()
        delay(10 * us)
        self.native_camera.off()

    @kernel
    def take_image(self):
        self.imaging_light.on()
        self.native_camera.on()
        delay(10 * us)
        self.native_camera.off()
        self.imaging_light.off()
